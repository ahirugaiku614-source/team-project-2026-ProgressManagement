from contextlib import ExitStack
import errno
import logging
import os
import tempfile
import threading


class ProvisioningRunner:
    """threadは実行器だけ。要求の所有権・状態は既存DBに保持する。"""
    def __init__(self,provisioner,session_factory):
        self.provisioner=provisioner;self.session_factory=session_factory;self.stop=threading.Event()
        self.thread=threading.Thread(target=self.run,name='durable-provisioning',daemon=True)
    def run(self):
        # On Linux the installed app directory stays mounted for the lifetime of
        # the container. A temp-file cleanup cannot create a second lock inode.
        with ExitStack() as resources:
            if os.name == 'nt':
                import msvcrt
                path = os.path.join(tempfile.gettempdir(), 'team-provisioning-runner.lock')
                lock = resources.enter_context(open(path, 'a+b'))
            else:
                import fcntl
                fd = os.open(os.path.dirname(os.path.abspath(__file__)), os.O_RDONLY | os.O_DIRECTORY)
                resources.callback(os.close, fd)
            while not self.stop.is_set():
                try:
                    if os.name == 'nt':
                        lock.seek(0)
                        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                    self.stop.wait(1)
                    continue
                self._dispatch()
                return

    def _dispatch(self):
        while not self.stop.is_set():
            try:
                if self.provisioner is not None:
                    with self.session_factory() as db:
                        from app.provisioning_jobs import process_one
                        process_one(self.provisioner, db, stop_requested=self.stop.is_set)
                if not self.stop.is_set():
                    with self.session_factory() as db:
                        from app.team_cleanup import process_cleanup
                        process_cleanup(db, self.provisioner)
            except Exception as error:
                # 生例外・認証情報は出力せず、永続台帳を成功/失敗へ推測で書き換えない。
                logging.getLogger(__name__).warning('配備ジョブの確認を保留しました (%s)',type(error).__name__)
            self.stop.wait(1)
    def start(self):self.thread.start()
    def close(self):
        self.stop.set();self.thread.join(timeout=1)
        # 実行中のRPCを再送しない。process終了時もIN_FLIGHTを保持する。
