"""Fixed rootless-helper entry point. Only exact children of a management bind mount are eligible."""
import hashlib
import json
import os
import sqlite3
import stat
import sys
from pathlib import Path
from uuid import UUID


def require(value):
    if not value:
        raise ValueError("Workspace cleanup identity mismatch")


def identity(st):
    return [st.st_dev, st.st_ino]


def mount_id(fd):
    return next(line for line in Path(f'/proc/self/fdinfo/{fd}').read_text().splitlines()
                if line.startswith('mnt_id:'))


def erase(parent, name, expected, mount):
    fd = os.open(name, os.O_NOFOLLOW | os.O_PATH, dir_fd=parent)
    try:
        info = os.fstat(fd)
        require(identity(info) == expected and mount_id(fd) == mount)
        if stat.S_ISDIR(info.st_mode):
            child = os.open(name, os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=parent)
            try:
                require(identity(os.fstat(child)) == expected and mount_id(child) == mount)
                for entry in os.listdir(child):
                    erase(child, entry, identity(os.stat(entry, dir_fd=child, follow_symlinks=False)), mount)
            finally:
                os.close(child)
            require(identity(os.stat(name, dir_fd=parent, follow_symlinks=False)) == expected)
            os.rmdir(name, dir_fd=parent)
        else:
            require(info.st_nlink == 1)
            require(identity(os.stat(name, dir_fd=parent, follow_symlinks=False)) == expected)
            os.unlink(name, dir_fd=parent)
    finally:
        os.close(fd)


def inspect_manifest(parent, name, context):
    fd = os.open(name, os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, 'rb') as source:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_mode & 0o077 == 0)
        raw = source.read(1024 * 1024 + 1)
        require(len(raw) <= 1024 * 1024)
        record = json.loads(raw)['proof']
    for k in ('workspace_id', 'basis_id', 'source_generation'):
        require(record[k] == context[k])
    for k in ('team_id', 'project_id', 'task_id'):
        require(record['target'][k] == context[k])
    require(record['target']['student_id'] == context['member_id'])
    return hashlib.sha256(raw).hexdigest()


def collector_settled(root):
    # A pending or unknown submission is evidence, not disposable scratch data.
    file = root / 'ledger' / 'requests.sqlite'
    require(not file.parent.is_symlink() and stat.S_ISREG(file.lstat().st_mode))
    with sqlite3.connect(file.as_uri() + '?mode=ro', uri=True) as db:
        require(db.execute('PRAGMA quick_check').fetchall() == [('ok',)])
        require(db.execute("SELECT count(*) FROM requests WHERE state <> 'COMPLETE'").fetchone() == (0,))


def task(root, request):
    action, kind, context = request['action'], request['kind'], request['context']
    ws = str(UUID(context['workspace_id']))
    name = {'workspace': 'w-' + ws, 'manifest': 'm-' + ws + '.json',
            'runtime': ws, 'collector': ws}[kind]
    require(action in ('inspect', 'erase'))
    parent = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return None
        require(stat.S_ISREG(info.st_mode) if kind == 'manifest' else stat.S_ISDIR(info.st_mode))
        pin = {'parent': identity(os.fstat(parent)), 'target': identity(info)}
        if kind == 'manifest':
            pin['proof'] = inspect_manifest(parent, name, context)
        if kind == 'collector':
            collector_settled(root / name)
        if action == 'erase':
            require(pin == request['pin'])
            erase(parent, name, pin['target'], mount_id(parent))
            os.fsync(parent)
        return pin
    finally:
        os.close(parent)


if __name__ == '__main__':
    print(json.dumps(task(Path('/assets'), json.load(sys.stdin))))
