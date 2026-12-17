"""ローカル編集との受け渡し。サーバー上のパスへの直接展開・上書きは行わない。"""
from datetime import datetime
import hashlib
import json
import re
import unicodedata
from uuid import uuid4

from app.models import LocalFileExport
from app.review_git import MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES, ReviewLimit, ReviewInvalid, valid_path
from app.task_review import TaskReviewError, digest, eligible, preview_diff


_EXTENSIONS = {'html', 'htm', 'css', 'js', 'mjs', 'ts', 'jsx', 'tsx', 'vue', 'md', 'txt',
               'py', 'java', 'c', 'cpp', 'h', 'json'}
_RESERVED = re.compile(r'^(con|prn|aux|nul|clock\$|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])(?:\.|$)', re.I)
_PRIVATE = re.compile(r'credential|secret|password|passwd|firebase|token|private[-_]?key|service[-_]?account|'
                      r'id_(?:rsa|ed25519)|^(?:config|package(?:-lock)?|tsconfig)\.json$|'
                      r'(?:^|\.)(?:lnk|url|symlink|zip|rar|7z|tar|tgz|xz|gz|bz2|zst|iso|jar|war|'
                      r'key|pem|p12|pfx|env|git)(?:\.|$)', re.I)
_SECRET = re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY|(?:api[-_]?key|access[-_]?key|password|passwd|'
                     r'token|secret|private[-_]?key|client[-_]?secret)["\x27]?\s*[:=]\s*\S|'
                     r'bearer\s+\S|AIza[\w-]{35}|gh[pousr]_\w{20,}|AKIA[A-Z0-9]{16}|'
                     r'eyJ[\w-]+\.[\w-]+\.[\w-]+|://[^/\s]+:[^/\s]+@', re.I)


def invalid():
    raise TaskReviewError('LOCAL_FILE_INVALID')


def check_path(path):
    try:
        valid_path(path)
    except (ReviewInvalid, UnicodeError):
        invalid()
    if (not eligible(path) or path.rsplit('.', 1)[-1].lower() not in _EXTENSIONS or '.' not in path
            or unicodedata.normalize('NFKC', path) != path or re.search(r'[<>:"|?*%]', path)
            or any(unicodedata.category(c) in ('Cf', 'Cc', 'Cs') for c in path)):
        invalid()
    for part in path.split('/'):
        if (part.startswith('.') or part.endswith('.') or part != part.strip()
                or _RESERVED.match(part.split('.', 1)[0].rstrip())
                or _PRIVATE.search(part) or len(part.encode('utf-16-le')) > 510):
            invalid()


def check_tree(paths):
    # Windowsでは大文字小文字だけの違いも同じパスになり得る。親の別名も拒否する。
    names = {}
    for path in paths:
        check_path(path)
        parts = path.split('/')
        for i in range(1, len(parts) + 1):
            key = '/'.join(parts[:i])
            if names.setdefault(key.casefold(), key) != key or i < len(parts) and key in paths:
                invalid()


def text(body):
    if len(body) > MAX_FILE_BYTES:
        raise ReviewLimit()
    try:
        content = body.decode('utf-8')
    except UnicodeError:
        invalid()
    if (re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]', content)
            or body.startswith((b'PK\x03\x04', b'PK\x05\x06', b'PK\x07\x08', b'Rar!', b'7z\xbc\xaf'))
            or body[257:262] == b'ustar' or _SECRET.search(content)):
        invalid()
    return content


def validate_saved(files):
    if len(files) > MAX_FILES or sum(len(body) for _, body in files.values()) > MAX_TOTAL_BYTES:
        raise ReviewLimit()
    check_tree(files)
    for mode, body in files.values():
        if mode not in ('100644', '100755'):
            invalid()
        text(body)


def selection(local):
    if len(local.files) + len(local.deletions) > MAX_FILES:
        raise ReviewLimit()
    changes = {}
    size = 0
    for item in local.files:
        if item.path in changes:
            invalid()
        try:
            data = item.content.encode('utf-8')
        except UnicodeError:
            invalid()
        size += len(data)
        if size > MAX_TOTAL_BYTES:
            raise ReviewLimit()
        text(data)
        changes[item.path] = data
    for path in local.deletions:
        if path in changes:
            invalid()
        changes[path] = None
    check_tree(changes)
    if not changes:
        raise TaskReviewError('LOCAL_NO_CHANGES')
    return changes


def selection_digest(local, changes):
    return digest([str(local.export_id), {p: None if v is None else hashlib.sha256(v).hexdigest()
                                        for p, v in changes.items()}])


def export_files(db, old, binding, head, saved, manifest):
    validate_saved(saved)
    export_id = str(uuid4())
    result = {'export_id': export_id, 'files': [
        {'path': path, 'content': body.decode('utf-8'), 'sha256': manifest[path][1]}
        for path, (_, body) in sorted(saved.items())]}
    db.add(LocalFileExport(id=export_id, basis_id=old.id, binding=binding, head=head,
                           manifest=json.dumps(manifest, sort_keys=True), created_at=datetime.utcnow()))
    db.commit()
    return result


def merge_selection(exported, saved, changes):
    """各ファイルで、取得時から保存側と手元側が別々に変更された場合は停止する。"""
    validate_saved(saved)
    check_tree(set(exported) | set(saved) | set(changes))
    result = dict(saved)
    rows = []
    for path, data in sorted(changes.items()):
        before = exported.get(path)
        current = saved.get(path)
        if data is None and before is None:
            invalid()
        if data is not None and before and hashlib.sha256(data).hexdigest() == before[1]:
            continue
        if data is not None and current and current[1] == data:
            continue
        actual = [current[0], hashlib.sha256(current[1]).hexdigest()] if current else None
        if before != actual:
            raise TaskReviewError('LOCAL_CONFLICT')
        if data is None:
            del result[path]
            change = 'DELETED'
        else:
            result[path] = (current[0] if current else '100644', data)
            change = 'MODIFIED' if current else 'ADDED'
        rows.append({'path': path, 'change': change})
    if not rows:
        raise TaskReviewError('LOCAL_NO_CHANGES')
    validate_saved(result)
    actions = {'ADDED': 'add', 'MODIFIED': 'update', 'DELETED': 'delete'}
    diff = preview_diff(saved, result, rows)
    if diff['truncated'] or any(f['binary'] or f['truncated'] for f in diff['files']):
        raise ReviewLimit()
    return result, {'changes': [{'path': r['path'], 'action': actions[r['change']]} for r in rows],
                    'diff': diff}
