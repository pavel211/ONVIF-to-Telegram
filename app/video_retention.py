import os
import time
import threading
import logging


log = logging.getLogger("camera-monitor.retention")


class VideoRetention:

    def __init__(
        self,
        video_dir,
        queue_dir,
        retention_days=14,
        max_size_gb=1,
        check_interval=3600
    ):

        self.video_dir = video_dir
        self.queue_dir = queue_dir

        self.retention_days = int(
            retention_days
        )

        self.max_size_bytes = int(
            float(max_size_gb)
            * 1024
            * 1024
            * 1024
        )

        self.check_interval = int(
            check_interval
        )

        self.running = False
        self.thread = None

        os.makedirs(
            self.video_dir,
            exist_ok=True
        )

        log.info(
            "Video retention initialized"
        )

        log.info(
            "Video directory: %s",
            self.video_dir
        )

        log.info(
            "Retention days: %d",
            self.retention_days
        )

        log.info(
            "Maximum archive size: %.2f GB",
            self.max_size_bytes
            / 1024
            / 1024
            / 1024
        )

        log.info(
            "Retention check interval: %d sec",
            self.check_interval
        )

    # =========================================================
    # GET VIDEO FILES
    # =========================================================

    def get_video_files(self):

        files = []

        try:

            for filename in os.listdir(
                self.video_dir
            ):

                path = os.path.join(
                    self.video_dir,
                    filename
                )

                # Только обычные файлы.
                if not os.path.isfile(path):

                    continue

                # Только MP4.
                if not filename.lower().endswith(
                    ".mp4"
                ):

                    continue

                try:

                    stat = os.stat(path)

                    files.append(
                        {
                            "path": path,
                            "name": filename,
                            "size": stat.st_size,
                            "mtime": stat.st_mtime
                        }
                    )

                except OSError as exc:

                    log.warning(
                        "Cannot stat video %s: %s",
                        path,
                        exc
                    )

        except Exception as exc:

            log.error(
                "Cannot read video directory: %s",
                exc
            )

        return files

    # =========================================================
    # GET QUEUED FILES
    # =========================================================

    def get_queued_files(self):

        queued = set()

        try:

            if not os.path.isdir(
                self.queue_dir
            ):

                return queued

            for filename in os.listdir(
                self.queue_dir
            ):

                queue_file = os.path.join(
                    self.queue_dir,
                    filename
                )

                # Нас интересуют только симлинки.
                if not os.path.islink(
                    queue_file
                ):

                    continue

                # Получаем реальный файл.
                target = os.path.realpath(
                    queue_file
                )

                target = os.path.abspath(
                    target
                )

                queued.add(
                    target
                )

        except Exception as exc:

            log.error(
                "Cannot read Telegram queue: %s",
                exc
            )

        return queued

    # =========================================================
    # DELETE OLD FILES
    # =========================================================

    def delete_old_files(
        self,
        files,
        queued_files
    ):

        now = time.time()

        max_age = (
            self.retention_days
            * 24
            * 60
            * 60
        )

        deleted = 0

        for item in files:

            path = item["path"]

            # Файл находится в Telegram queue.
            #
            # Пока он не отправлен, удалять его нельзя.
            if path in queued_files:

                continue

            age = now - item["mtime"]

            if age <= max_age:

                continue

            try:

                os.remove(
                    path
                )

                deleted += 1

                log.info(
                    "Deleted old video: %s "
                    "(age %.1f days)",
                    path,
                    age / 86400
                )

            except Exception as exc:

                log.error(
                    "Cannot delete old video %s: %s",
                    path,
                    exc
                )

        return deleted

    # =========================================================
    # CALCULATE TOTAL SIZE
    # =========================================================

    def calculate_size(
        self,
        files
    ):

        total = 0

        for item in files:

            total += item["size"]

        return total

    # =========================================================
    # DELETE FILES BY SIZE
    # =========================================================

    def delete_by_size(
        self,
        files,
        queued_files
    ):

        total_size = self.calculate_size(
            files
        )

        if total_size <= self.max_size_bytes:

            return 0

        log.warning(
            "Video archive exceeds size limit:"
        )

        log.warning(
            "  Current: %.2f GB",
            total_size
            / 1024
            / 1024
            / 1024
        )

        log.warning(
            "  Limit: %.2f GB",
            self.max_size_bytes
            / 1024
            / 1024
            / 1024
        )

        # Старые файлы первыми.
        files_sorted = sorted(
            files,
            key=lambda item: item["mtime"]
        )

        deleted = 0

        for item in files_sorted:

            if total_size <= self.max_size_bytes:

                break

            path = item["path"]

            # Не удаляем файл, который ожидает отправки
            # в Telegram.
            if path in queued_files:

                log.info(
                    "Skipping queued video: %s",
                    path
                )

                continue

            try:

                os.remove(
                    path
                )

                total_size -= item["size"]

                deleted += 1

                log.info(
                    "Deleted video to reduce archive size: "
                    "%s (%.2f MB)",
                    path,
                    item["size"]
                    / 1024
                    / 1024
                )

            except Exception as exc:

                log.error(
                    "Cannot delete video %s: %s",
                    path,
                    exc
                )

        log.info(
            "Archive size after cleanup: %.2f GB",
            total_size
            / 1024
            / 1024
            / 1024
        )

        return deleted

    # =========================================================
    # CLEANUP
    # =========================================================

    def cleanup(self):

        log.info(
            "Starting video archive cleanup"
        )

        files = self.get_video_files()

        if not files:

            log.info(
                "Video archive is empty"
            )

            return

        queued_files = self.get_queued_files()

        if queued_files:

            log.info(
                "Videos currently waiting for Telegram: %d",
                len(queued_files)
            )

        total_size = self.calculate_size(
            files
        )

        log.info(
            "Video archive:"
        )

        log.info(
            "  Files: %d",
            len(files)
        )

        log.info(
            "  Size: %.2f GB",
            total_size
            / 1024
            / 1024
            / 1024
        )

        # -----------------------------------------------------
        # First: delete files older than retention_days
        # -----------------------------------------------------

        deleted_by_age = self.delete_old_files(
            files,
            queued_files
        )

        # -----------------------------------------------------
        # Read directory again because files may have
        # been deleted.
        # -----------------------------------------------------

        files = self.get_video_files()

        # -----------------------------------------------------
        # Second: enforce maximum size
        # -----------------------------------------------------

        deleted_by_size = self.delete_by_size(
            files,
            queued_files
        )

        total_deleted = (
            deleted_by_age
            + deleted_by_size
        )

        if total_deleted:

            log.info(
                "Video archive cleanup completed: "
                "%d file(s) deleted",
                total_deleted
            )

        else:

            log.info(
                "Video archive cleanup completed: "
                "nothing to delete"
            )

    # =========================================================
    # WORKER
    # =========================================================

    def worker(self):

        log.info(
            "Video retention worker started"
        )

        # Выполняем cleanup сразу после запуска.
        try:

            self.cleanup()

        except Exception as exc:

            log.exception(
                "Initial video cleanup error: %s",
                exc
            )

        while self.running:

            # Ждём до следующей проверки.
            #
            # Проверяем running каждую секунду,
            # чтобы shutdown не зависал на час.
            for _ in range(
                self.check_interval
            ):

                if not self.running:

                    break

                time.sleep(1)

            if not self.running:

                break

            try:

                self.cleanup()

            except Exception as exc:

                log.exception(
                    "Video retention worker error: %s",
                    exc
                )

        log.info(
            "Video retention worker stopped"
        )

    # =========================================================
    # START
    # =========================================================

    def start(self):

        if self.running:

            log.warning(
                "Video retention worker "
                "is already running"
            )

            return

        self.running = True

        self.thread = threading.Thread(
            target=self.worker,
            name="video-retention",
            daemon=True
        )

        self.thread.start()

        log.info(
            "Video retention worker "
            "started successfully"
        )

    # =========================================================
    # STOP
    # =========================================================

    def stop(self):

        if not self.running:

            return

        log.info(
            "Stopping video retention worker..."
        )

        self.running = False

        if self.thread:

            self.thread.join(
                timeout=5
            )

        self.thread = None

        log.info(
            "Video retention worker stopped"
        )

