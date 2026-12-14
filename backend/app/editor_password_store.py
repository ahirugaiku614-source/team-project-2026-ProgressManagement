"""利用者ごとのEditor資格情報。対象認可とトランザクションは呼出側が管理する。"""
import json
import os
import stat
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidKey, InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from sqlalchemy import false, or_, select, update

from app.models import EditorPasswordAccount as Account, EditorPasswordSlot as Slot, User


POOL_SIZE = 3


class EditorPasswordError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def load_key(path):
    """管理者が用意した読取り専用mountから32バイトの鍵を読み取る。"""
    if os.name != "posix" or not path or not os.path.isabs(path):
        raise EditorPasswordError("EDITOR_PASSWORD_UNAVAILABLE")
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            info = os.fstat(f.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid not in {0, os.geteuid()}
                    or stat.S_IMODE(info.st_mode) != 0o400
                    or not os.fstatvfs(f.fileno()).f_flag & os.ST_RDONLY):
                raise EditorPasswordError("EDITOR_PASSWORD_UNAVAILABLE")
            value = f.read(33)
    except OSError:
        raise EditorPasswordError("EDITOR_PASSWORD_UNAVAILABLE") from None
    if len(value) != 32:
        raise EditorPasswordError("EDITOR_PASSWORD_UNAVAILABLE")
    return value


def _hash(password):
    # 補充用の照合値にも、各Editor用の照合値にも独立したsaltを使う。
    return Argon2id(salt=os.urandom(16), length=32, iterations=3, lanes=1,
                    memory_cost=32768).derive_phc_encoded(password)


def _aad(*fields):
    return json.dumps(["editor-password-v1", *fields], separators=(",", ":")).encode("ascii")


def _seal(key, aad, value):
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, value.encode("ascii"), aad)


def _open(key, aad, envelope):
    try:
        return AESGCM(key).decrypt(envelope[:12], envelope[12:], aad).decode("ascii")
    except (InvalidTag, ValueError, UnicodeError):
        raise EditorPasswordError("EDITOR_PASSWORD_UNAVAILABLE") from None


def _locked_account(db, user_id):
    # 初期設定前でも必ず存在する利用者行をロックする。
    if db.get_bind().dialect.name == "sqlite":
        # SQLite は FOR UPDATE を無視する。行を書き換えず先に書込みトランザクションを取得する。
        db.execute(update(Account).where(false()).values(version=Account.version))
    if db.scalar(select(User.id).where(User.id == user_id).with_for_update()) is None:
        raise EditorPasswordError("EDITOR_PASSWORD_DENIED")
    return db.get(Account, user_id, populate_existing=True)


def status(db, user_id):
    account = db.get(Account, user_id, populate_existing=True)
    if account is None:
        return {"configured": False, "available": 0, "version": 0}
    available = db.query(Slot).filter_by(user_id=user_id, version=account.version, state="AVAILABLE").count()
    return {"configured": True, "available": available, "version": account.version}


def configure(db, user_id, password, version, operation, key):
    if (not isinstance(password, str) or not 12 <= len(password) <= 128
            or password.strip() != password or not password.isprintable()):
        raise EditorPasswordError("EDITOR_PASSWORD_INVALID")
    if operation not in {"initialize", "reset", "refill"}:
        raise EditorPasswordError("EDITOR_PASSWORD_INVALID")
    account = _locked_account(db, user_id)
    if (type(version) is not int or version != (account.version if account else 0)
            or (operation == "initialize") != (account is None)):
        raise EditorPasswordError("EDITOR_PASSWORD_VERSION_CONFLICT")
    raw = password.encode("utf-8")
    if account is None:
        account = Account(user_id=user_id, version=1)
        db.add(account)
    elif operation == "reset":
        previous = db.query(Slot).filter_by(user_id=user_id, version=version)
        previous.filter_by(state="AVAILABLE").delete(synchronize_session=False)
        previous.filter(Slot.state.in_(("ASSIGNED", "APPLIED"))).update(
            {"state": "PENDING_RESET", "ciphertext": None}, synchronize_session=False)
        account.version += 1
    if operation == "refill":
        try:
            Argon2id.verify_phc_encoded(raw, _open(key, _aad("verifier", user_id, version), account.verifier))
        except InvalidKey:
            raise EditorPasswordError("EDITOR_PASSWORD_DENIED") from None
        if db.query(Slot.id).filter_by(user_id=user_id, version=version, state="AVAILABLE").first():
            return status(db, user_id)
    else:
        account.verifier = _seal(key, _aad("verifier", user_id, account.version), _hash(raw))
        db.flush()
    for _ in range(POOL_SIZE):
        slot_id = str(uuid4())
        aad = _aad("available", user_id, account.version, slot_id)
        db.add(Slot(id=slot_id, user_id=user_id, version=account.version, state="AVAILABLE",
                    ciphertext=_seal(key, aad, _hash(raw))))
    db.flush()
    return status(db, user_id)


def allocate(db, user_id, workspace, generation, request_id, key):
    """対象の認可・分離を確認後、RPC送信前に1件を割り当てる。"""
    try:
        if (str(UUID(workspace)) != workspace or str(UUID(request_id)) != request_id
                or type(generation) is not int or generation < 1):
            raise ValueError
    except (ValueError, AttributeError, TypeError):
        raise EditorPasswordError("EDITOR_PASSWORD_TARGET_MISMATCH") from None
    account = _locked_account(db, user_id)
    if account is None:
        raise EditorPasswordError("EDITOR_PASSWORD_SETUP_REQUIRED")
    matches = db.scalars(select(Slot).where(or_((Slot.user_id == user_id) & (Slot.request_id == request_id),
        (Slot.workspace_id == workspace) & (Slot.generation == generation)))
        .execution_options(populate_existing=True)).all()
    if matches:
        slot = matches[0]
        if (len(matches) != 1 or (slot.user_id, slot.workspace_id, slot.generation, slot.request_id)
                != (user_id, workspace, generation, request_id)):
            raise EditorPasswordError("EDITOR_PASSWORD_TARGET_MISMATCH")
        if slot.state not in {"ASSIGNED", "APPLIED"} or slot.version != account.version:
            raise EditorPasswordError("EDITOR_PASSWORD_VERSION_CONFLICT")
        aad = _aad("assigned", user_id, slot.version, slot.id, workspace, generation, request_id)
        return slot.version, _open(key, aad, slot.ciphertext)
    slot = db.scalars(select(Slot).filter_by(user_id=user_id, version=account.version, state="AVAILABLE")
                      .order_by(Slot.id).limit(1).execution_options(populate_existing=True)).first()
    if slot is None:
        raise EditorPasswordError("EDITOR_PASSWORD_REFILL_REQUIRED")
    value = _open(key, _aad("available", user_id, slot.version, slot.id), slot.ciphertext)
    applied = _aad("assigned", user_id, slot.version, slot.id, workspace, generation, request_id)
    slot.ciphertext = _seal(key, applied, value)
    slot.state, slot.workspace_id, slot.generation, slot.request_id = "ASSIGNED", workspace, generation, request_id
    db.flush()
    return slot.version, value


def assigned_recovery_hash(db, slot, request_id):
    if (slot.request_id != request_id or slot.state != 'ASSIGNED'
            or deployment_version(db, slot) != slot.version):
        raise EditorPasswordError('EDITOR_PASSWORD_TARGET_MISMATCH')
    key_file = os.environ.get('EDITOR_PASSWORD_KEY_FILE')
    if not key_file:
        raise EditorPasswordError('EDITOR_PASSWORD_UNAVAILABLE')
    aad = _aad('assigned', slot.user_id, slot.version, slot.id,
               slot.workspace_id, slot.generation, request_id)
    return _open(load_key(key_file), aad, slot.ciphertext)


def deployment_version(db, slot):
    from app.models import EditorPasswordRollout
    from sqlalchemy import inspect, func
    if inspect(db.connection()).has_table(EditorPasswordRollout.__tablename__):
        original = db.scalar(select(func.min(EditorPasswordRollout.deployed_version))
                             .filter_by(slot_id=slot.id))
        if original is not None:
            return original
    return slot.version


def mark_applied(db, user_id, workspace, generation, request_id, version):
    """署名付き最終照合が成立した起動だけを、READY確定と同じトランザクションで記録する。"""
    account = _locked_account(db, user_id)
    if account is None or account.version != version:
        raise EditorPasswordError("EDITOR_PASSWORD_VERSION_CONFLICT")
    slot = db.scalars(select(Slot).filter_by(user_id=user_id, workspace_id=workspace,
        generation=generation, request_id=request_id, version=version)
        .execution_options(populate_existing=True)).one_or_none()
    if slot is None or slot.state not in {"ASSIGNED", "APPLIED"}:
        raise EditorPasswordError("EDITOR_PASSWORD_TARGET_MISMATCH")
    slot.state = "APPLIED"
    db.flush()


def application_state(db, user_id, workspace, generation):
    """呼出側で認可済みのEditorについて公開できる反映状態のみを返す。"""
    applied = db.scalar(select(Slot.id).join(Account, Account.user_id == Slot.user_id)
        .where(Slot.user_id == user_id, Slot.workspace_id == workspace, Slot.generation == generation,
               Slot.state == "APPLIED", Slot.version == Account.version))
    return "applied" if applied else "pending"
