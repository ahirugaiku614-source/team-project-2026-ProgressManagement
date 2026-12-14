"""Linux-only, backend-owned project storage. Never mount it into user editors.

All traversal uses directory descriptors and O_NOFOLLOW. Publication uses Linux
renameat2(RENAME_NOREPLACE), so even an unexpected destination is never replaced.
Failed staging directories are retained for inspection; retries use new names.
"""

import ctypes
import errno
import json
import os
from pathlib import PurePosixPath
import stat
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager


class StorageConflict(Exception):
    pass


class StorageUnavailable(Exception):
    pass


class ProjectStorage:
    def __init__(self, root):
        path = PurePosixPath(root)
        if not path.is_absolute() or ".." in path.parts or str(path) == "/":
            raise StorageUnavailable("Invalid project storage configuration")
        if sys.platform != "linux":
            raise StorageUnavailable("Project storage requires Linux")
        self.root = path

    @staticmethod
    def _id(value):
        if type(value) is not int or value <= 0:
            raise StorageConflict("Invalid storage identifier")
        return str(value)

    @contextmanager
    def _directory(self, parent, name, create=False):
        if create:
            try:
                os.mkdir(name, mode=0o700, dir_fd=parent)
            except FileExistsError:
                pass
        try:
            descriptor = os.open(
                name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent,
            )
        except OSError as error:
            if error.errno in (errno.ELOOP, errno.ENOTDIR):
                raise StorageConflict("Unsafe storage directory") from error
            raise
        try:
            yield descriptor
        finally:
            os.close(descriptor)

    @contextmanager
    def _root(self, create=False):
        from contextlib import ExitStack
        with ExitStack() as stack:
            current = stack.enter_context(self._directory(None, "/"))
            for component in self.root.parts[1:]:
                current = stack.enter_context(self._directory(current, component, create))
            yield current

    @contextmanager
    def _project(self, project_id, create=False):
        with self._root(create) as root:
            with self._directory(root, "projects", create) as projects:
                with self._directory(projects, self._id(project_id), create) as project:
                    yield project

    @contextmanager
    def _lock(self, project, *, wait=True):
        import fcntl
        try:
            fd = os.open(".init.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=project)
        except OSError as error:
            if error.errno == errno.ELOOP:
                raise StorageConflict("Unsafe storage lock") from error
            raise
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise StorageConflict("Unsafe storage lock")
            deadline = time.monotonic() + 10
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    # レビュー経路はDBロックを保持して入る場合がある。Gitロックを
                    # 待たずに返し、Git→DBとの循環待ちを作らない。初期化は従来どおり。
                    if not wait or time.monotonic() >= deadline:
                        raise StorageUnavailable("Project initialization is busy; retry later")
                    time.sleep(0.05)
            yield
        finally:
            os.close(fd)

    @staticmethod
    def _read(directory, name):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except OSError as error:
            if error.errno == errno.ELOOP:
                raise StorageConflict("Unsafe storage file") from error
            raise
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 16384:
                raise StorageConflict("Unsafe storage file")
            return os.read(fd, 16385).decode("utf-8")
        finally:
            os.close(fd)

    def _check_tree(self, directory, sync=False):
        # Reject symlinks (including dangling ones), special files and hard links
        # anywhere inside a published repository, without following them.
        for name in os.listdir(directory):
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                with self._directory(directory, name) as child:
                    self._check_tree(child, sync)
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise StorageConflict("Unsafe repository contents")
            elif sync:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                try:
                    opened = os.fstat(fd)
                    if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                        raise StorageConflict("Unsafe repository contents")
                    os.fsync(fd)
                finally:
                    os.close(fd)
        if sync:
            os.fsync(directory)

    def _state(self, parent, name, identity, bare):
        try:
            with self._directory(parent, name) as directory:
                self._check_tree(directory)
                try:
                    with self._directory(directory, "." if bare else ".git") as git:
                        marker = json.loads(self._read(git, ".storage-ready.json"))
                        if marker != identity:
                            return "incomplete"
                        self._read(git, "HEAD")
                        self._read(git, "config")
                        for required in ("objects", "refs"):
                            with self._directory(git, required):
                                pass
                    return "ready"
                except (FileNotFoundError, ValueError, UnicodeError):
                    return "incomplete"
        except FileNotFoundError:
            return "missing"

    @staticmethod
    def _git(directory, *arguments):
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": "/nonexistent",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_TERMINAL_PROMPT": "0",
        }
        try:
            subprocess.run(
                ["git", "-c", "core.hooksPath=/dev/null", *arguments],
                cwd=f"/proc/self/fd/{directory}", pass_fds=(directory,), env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=30, check=True, shell=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise StorageUnavailable("Git initialization failed; retry later") from error

    @staticmethod
    def _publish(parent, source, destination):
        # Linux atomic publication that cannot overwrite even an empty directory.
        libc = ctypes.CDLL(None, use_errno=True)
        try:
            rename = libc.renameat2
        except AttributeError as error:
            raise StorageUnavailable("Atomic storage publication is unavailable") from error
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        if rename(parent, source.encode(), parent, destination.encode(), 1) != 0:
            error = ctypes.get_errno()
            if error == errno.EEXIST:
                raise StorageConflict("Storage destination already exists")
            raise StorageUnavailable("Atomic storage publication failed")
        os.fsync(parent)

    def _ensure(self, parent, name, identity, bare, remote=None):
        state = self._state(parent, name, identity, bare)
        if state == "ready":
            return
        if state != "missing":
            raise StorageConflict("Existing storage is incomplete; operator inspection required")
        stage = ".staging-" + uuid.uuid4().hex
        os.mkdir(stage, mode=0o700, dir_fd=parent)
        with self._directory(parent, stage) as directory:
            arguments = ["init", "--initial-branch=main", "--template="]
            if bare:
                arguments.append("--bare")
            self._git(directory, *arguments, ".")
            if remote:
                self._git(directory, "remote", "add", "origin", remote)
            self._check_tree(directory, sync=True)
            with self._directory(directory, "." if bare else ".git") as git:
                fd = os.open(".storage-ready.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=git)
                with os.fdopen(fd, "w", encoding="utf-8") as marker:
                    json.dump(identity, marker)
                    marker.flush()
                    os.fsync(marker.fileno())
                os.fsync(git)
            os.fsync(directory)
        self._publish(parent, stage, name)

    @staticmethod
    def _identity(project_id, user_id=None):
        return {"version": 1, "project_id": project_id, "user_id": user_id}

    def initialize(self, project_id, user_id=None):
        self._id(project_id)
        if user_id is not None:
            self._id(user_id)
        with self._project(project_id, create=True) as project:
            with self._lock(project):
                self._ensure(project, "shared.git", self._identity(project_id), bare=True)
                if user_id is not None:
                    with self._directory(project, "workspaces", create=True) as workspaces:
                        self._ensure(
                            workspaces, str(user_id), self._identity(project_id, user_id), bare=False,
                            remote=str(self.root / "projects" / str(project_id) / "shared.git"),
                        )
        return self.status(project_id, user_id)

    def status(self, project_id, user_id=None):
        self._id(project_id)
        if user_id is not None:
            self._id(user_id)
        repository = workspace = "missing"
        try:
            with self._project(project_id) as project:
                repository = self._state(project, "shared.git", self._identity(project_id), bare=True)
                if user_id is not None:
                    try:
                        with self._directory(project, "workspaces") as workspaces:
                            workspace = self._state(workspaces, str(user_id), self._identity(project_id, user_id), bare=False)
                    except FileNotFoundError:
                        pass
        except FileNotFoundError:
            pass
        result = {"project_id": project_id, "repository_state": repository, "default_branch": "main"}
        if user_id is not None:
            result.update(user_id=user_id, workspace_state=workspace)
        return result

    @staticmethod
    def _pin(fd):
        info = os.fstat(fd)
        with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as metadata:
            mount = next(line.split()[1] for line in metadata if line.startswith("mnt_id:"))
        return [info.st_dev, info.st_ino, mount]

    def _cleanup_tree(self, fd, mount, *, remove=False):
        if self._pin(fd)[2] != mount:
            raise StorageConflict("Nested mount in project storage")
        for name in os.listdir(fd):
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                with self._directory(fd, name) as child:
                    self._cleanup_tree(child, mount, remove=remove)
                if remove:
                    os.rmdir(name, dir_fd=fd)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                leaf = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    opened = os.fstat(leaf)
                    if (not os.path.samestat(info, opened) or self._pin(leaf)[2] != mount):
                        raise StorageConflict("File identity or mount changed")
                finally:
                    os.close(leaf)
                if remove:
                    os.unlink(name, dir_fd=fd)
            else:
                raise StorageConflict("Unexpected project asset")

    def _cleanup_basis_journal(self, project, expected, mount, *, verify_refs):
        from app.review_git import ReviewGit
        from app.submission_git import decode_record, exact

        if expected is None:
            raise StorageConflict("Missing project basis bindings")
        with self._directory(project, "submission-journal") as journal:
            pin = self._pin(journal)
            owner, info = os.fstat(project), os.fstat(journal)
            if (pin[2] != mount or (info.st_uid, info.st_gid) != (owner.st_uid, owner.st_gid)
                    or stat.S_IMODE(info.st_mode) != 0o700):
                raise StorageConflict("Unsafe project journal directory")
            records = set(os.listdir(journal))
            if records - expected.keys() or (verify_refs and records != expected.keys()):
                raise StorageConflict("Unbound project journal entries")
            reader = ReviewGit(self)
            for name in records:
                info = os.stat(name, dir_fd=journal, follow_symlinks=False)
                if ((info.st_uid, info.st_gid) != (owner.st_uid, owner.st_gid)
                        or stat.S_IMODE(info.st_mode) != 0o600):
                    raise StorageConflict("Unsafe project journal record")
                if not exact(decode_record(reader.read(journal, name, expected=info)), expected[name]):
                    raise StorageConflict("Project journal does not match its basis")
            if verify_refs:
                with self._directory(project, "shared.git") as reader.shared:
                    packed = reader.packed_refs()
                    prefix = b"refs/work-bases/"
                    names = {ref[len(prefix):] for ref in packed if ref.startswith(prefix)}
                    try:
                        with self._directory(reader.shared, "refs") as refs:
                            with self._directory(refs, "work-bases") as bases:
                                names.update(os.fsencode(name) for name in os.listdir(bases))
                    except FileNotFoundError:
                        pass
                    if names != {record["id"].encode("ascii") for record in expected.values()}:
                        raise StorageConflict("Unbound project basis references")
                    for record in expected.values():
                        basis_id, base_commit = record["id"], record["base_commit"]
                        ref = b"refs/work-bases/" + basis_id.encode("ascii")
                        if (reader.read_ref(("work-bases", basis_id)) != base_commit
                                or (ref in packed and packed[ref] != base_commit)):
                            raise StorageConflict("Project basis reference does not match its journal")
            return pin

    def cleanup_project(self, project_id, operation_id, pins=None, *, basis_records=None):
        """管理側の対象を固定し、同一操作で退避したディレクトリだけを削除する。"""
        name = self._id(project_id)
        op = str(uuid.UUID(operation_id))
        tomb = f".cleanup-{name}-{op}"
        identity = {"project_id": project_id, "operation_id": op}
        if pins is not None and any(pins.get(k) != v for k, v in identity.items()):
            raise StorageConflict("Cleanup target mismatch")
        if basis_records and pins is not None and pins["target"] is None:
            raise StorageConflict("Missing project storage for recorded work bases")
        with self._root() as root:
            root_pin = self._pin(root)
            if pins is not None and pins["root"] != root_pin:
                raise StorageConflict("Storage root changed")
            if "projects" not in os.listdir(root):
                if basis_records:
                    raise StorageConflict("Missing project storage for recorded work bases")
                if pins is not None and pins["projects"] is not None:
                    raise StorageConflict("Storage directory disappeared")
                return {**identity, "root": root_pin, "projects": None, "target": None}
            with self._directory(root, "projects") as projects:
                parent_pin = self._pin(projects)
                entries = os.listdir(projects)
                receipt = None
                if pins is not None and pins["target"] is not None:
                    bound = pins["target"]
                    if (not isinstance(bound, list) or len(bound) != 3 or type(bound[0]) is not int
                            or type(bound[1]) is not int or not isinstance(bound[2], str)
                            or not bound[2].isascii() or not bound[2].isdecimal()):
                        raise StorageConflict("Invalid project binding")
                    receipt = tomb + "-empty-" + "-".join(map(str, bound))
                    if receipt in entries and name in entries:
                        raise StorageConflict("Project reappeared after cleanup")
                if pins is not None and pins["projects"] != parent_pin:
                    if pins["projects"] is None and pins["target"] is None and not {name, tomb}.intersection(entries):
                        return pins
                    raise StorageConflict("Storage directory changed")
                target_pin = None
                journal_pin = None
                if name in entries:
                    if tomb in entries:
                        raise StorageConflict("Conflicting cleanup directories")
                    with self._directory(projects, name) as target:
                        target_pin = self._pin(target)
                        if target_pin[2] != parent_pin[2]:
                            raise StorageConflict("Project is a separate mount")
                        if pins is not None and target_pin != pins["target"]:
                            raise StorageConflict("Project identity changed")
                        if ".init.lock" not in os.listdir(target):
                            raise StorageConflict("Missing project lock")
                        with self._lock(target, wait=False):
                            children = set(os.listdir(target))
                            allowed = {".init.lock", "shared.git", "workspaces", "submission-journal"}
                            if not {".init.lock", "shared.git"} <= children <= allowed:
                                raise StorageConflict("Unexpected project assets")
                            self._cleanup_tree(target, parent_pin[2])
                            if self._state(target, "shared.git", self._identity(project_id), True) != "ready":
                                raise StorageConflict("Missing project identity")
                            if "submission-journal" in children:
                                journal_pin = self._cleanup_basis_journal(
                                    target, basis_records, parent_pin[2], verify_refs=True,
                                )
                            elif basis_records:
                                raise StorageConflict("Missing project basis journal")
                            if "workspaces" in children:
                                with self._directory(target, "workspaces") as workspaces:
                                    for user in os.listdir(workspaces):
                                        if (not user.isascii() or not user.isdecimal() or int(user) <= 0
                                                or str(int(user)) != user or self._state(
                                                    workspaces, user, self._identity(project_id, int(user)), False) != "ready"):
                                            raise StorageConflict("Unverified project workspace")
                            if pins is not None:
                                if journal_pin != pins.get("basis_journal"):
                                    raise StorageConflict("Project journal identity changed")
                                if not os.path.samestat(os.fstat(target), os.stat(name, dir_fd=projects, follow_symlinks=False)):
                                    raise StorageConflict("Project identity changed")
                                self._publish(projects, name, tomb)
                if pins is None:
                    if tomb in entries:
                        raise StorageConflict("Unbound cleanup directory")
                    if target_pin is None and basis_records:
                        raise StorageConflict("Missing project storage for recorded work bases")
                    result = {**identity, "root": root_pin, "projects": parent_pin, "target": target_pin}
                    if journal_pin is not None:
                        result["basis_journal"] = journal_pin
                    return result
                if pins["target"] is None:
                    if tomb in os.listdir(projects):
                        raise StorageConflict("Unbound cleanup directory")
                    return pins

                # 空の完了マーカーは、管理下の親ディレクトリにだけ書く。対象が
                # 他所に移動して見えなくなっただけでは、物理削除の証明にならない。
                if tomb in os.listdir(projects):
                    with self._directory(projects, tomb) as target:
                        if self._pin(target) != pins["target"]:
                            raise StorageConflict("Cleanup directory identity changed")
                        children = set(os.listdir(target))
                        allowed = {".init.lock", "shared.git", "workspaces", "submission-journal"}
                        if children - allowed or (receipt in entries and children):
                            raise StorageConflict("Unexpected cleanup contents")
                        if receipt not in entries:
                            with self._lock(target, wait=False):
                                self._cleanup_tree(target, parent_pin[2])
                                if "submission-journal" in children:
                                    journal = self._cleanup_basis_journal(
                                        target, basis_records, parent_pin[2], verify_refs=False,
                                    )
                                    if journal != pins.get("basis_journal"):
                                        raise StorageConflict("Project journal identity changed")
                                self._cleanup_tree(target, parent_pin[2], remove=True)
                                os.fsync(target)
                                if os.listdir(target):
                                    raise StorageConflict("Cleanup directory not empty")
                                os.mkdir(receipt, 0o700, dir_fd=projects)
                                os.fsync(projects)
                    os.rmdir(tomb, dir_fd=projects)
                    os.fsync(projects)
                if receipt not in os.listdir(projects):
                    raise StorageConflict("Missing cleanup evidence")
                with self._directory(projects, receipt) as record:
                    if self._pin(record)[2] != parent_pin[2] or os.listdir(record):
                        raise StorageConflict("Invalid cleanup evidence")
                if {name, tomb}.intersection(os.listdir(projects)):
                    raise StorageConflict("Project deletion not confirmed")
                return pins


def get_project_storage():
    try:
        return ProjectStorage(os.environ.get("PROJECT_STORAGE_ROOT", "/var/lib/team-projects"))
    except StorageUnavailable as error:
        from fastapi import HTTPException
        raise HTTPException(status_code=503, detail=str(error)) from error
