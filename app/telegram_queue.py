import os
import time
import threading
import logging
import requests


log = logging.getLogger("camera-monitor.telegram")


class TelegramQueue:

    def __init__(
        self,
        queue_dir,
        bot_token,
        chat_id,
        proxy=None,
        retry_interval=60,
        check_interval=5
    ):

        self.queue_dir = queue_dir

        self.bot_token = bot_token
        self.chat_id = chat_id
        self.proxy = proxy

        self.retry_interval = int(retry_interval)
        self.check_interval = int(check_interval)

        self.running = False
        self.thread = None

        # Telegram API URL
        self.api_url = (
            "https://api.telegram.org/bot"
            + self.bot_token
        )

        # Создаём каталог очереди
        os.makedirs(
            self.queue_dir,
            exist_ok=True
        )

        log.info(
            "Telegram queue initialized"
        )

        log.info(
            "Telegram queue directory: %s",
            self.queue_dir
        )

        log.info(
            "Telegram chat: %s",
            self.chat_id
        )

        if self.proxy:

            log.info(
                "Telegram proxy: enabled"
            )

        else:

            log.info(
                "Telegram proxy: disabled"
            )

        log.info(
            "Telegram retry interval: %d sec",
            self.retry_interval
        )

        log.info(
            "Telegram queue check interval: %d sec",
            self.check_interval
        )

    # =========================================================
    # ADD FILE TO QUEUE
    # =========================================================

    def add(self, filename):

        if not filename:

            log.error(
                "Cannot add empty filename to Telegram queue"
            )

            return False

        # Проверяем существование реального файла
        if not os.path.isfile(filename):

            log.error(
                "Cannot add file to Telegram queue: "
                "file does not exist: %s",
                filename
            )

            return False

        # Получаем абсолютный путь
        filename = os.path.abspath(
            filename
        )

        # Имя файла в очереди
        queue_file = os.path.join(
            self.queue_dir,
            os.path.basename(filename)
        )

        # Проверяем существование файла или симлинка.
        # lexists() специально используется для симлинков.
        if os.path.lexists(queue_file):

            log.warning(
                "File already exists in Telegram queue: %s",
                queue_file
            )

            return True

        try:

            os.symlink(
                filename,
                queue_file
            )

            log.info(
                "Added video to Telegram queue:"
            )

            log.info(
                "  Queue: %s",
                queue_file
            )

            log.info(
                "  Target: %s",
                filename
            )

            return True

        except Exception as exc:

            log.error(
                "Cannot create Telegram queue link:"
            )

            log.error(
                "  Queue: %s",
                queue_file
            )

            log.error(
                "  Target: %s",
                filename
            )

            log.error(
                "  Error: %s",
                exc
            )

            return False

    # =========================================================
    # GET QUEUE
    # =========================================================

    def get_queue(self):

        try:

            files = []

            for filename in os.listdir(
                self.queue_dir
            ):

                path = os.path.join(
                    self.queue_dir,
                    filename
                )

                # В очереди должны быть только симлинки
                if not os.path.islink(path):

                    continue

                # Только MP4
                if not filename.lower().endswith(
                    ".mp4"
                ):

                    continue

                files.append(path)

            # Файлы имеют формат:
            #
            # motion_2026-08-19_21-30-15.mp4
            #
            # поэтому сортировка имени одновременно
            # сортирует их по времени создания.
            files.sort(
                key=lambda x: os.path.basename(x)
            )

            return files

        except Exception as exc:

            log.error(
                "Cannot read Telegram queue: %s",
                exc
            )

            return []

    # =========================================================
    # REMOVE QUEUE ITEM
    # =========================================================

    def remove(self, queue_file):

        try:

            # lexists() позволяет удалить даже
            # битый симлинк.
            if os.path.lexists(queue_file):

                os.unlink(
                    queue_file
                )

                log.info(
                    "Removed from Telegram queue: %s",
                    queue_file
                )

            return True

        except Exception as exc:

            log.error(
                "Cannot remove Telegram queue item %s: %s",
                queue_file,
                exc
            )

            return False

    # =========================================================
    # SEND VIDEO TO TELEGRAM
    # =========================================================

    def send_video(self, filename):

        if not os.path.isfile(filename):

            log.error(
                "Cannot send video: file does not exist: %s",
                filename
            )

            return False

        file_size = os.path.getsize(
            filename
        )

        log.info(
            "Sending video to Telegram:"
        )

        log.info(
            "  File: %s",
            filename
        )

        log.info(
            "  Size: %.2f MB",
            file_size / 1024 / 1024
        )

        url = (
            self.api_url
            + "/sendVideo"
        )

        proxies = None

        if self.proxy:

            proxies = {
                "http": self.proxy,
                "https": self.proxy
            }

        try:

            # Открываем файл только на время отправки.
            with open(
                filename,
                "rb"
            ) as video_file:

                files = {
                    "video": (
                        os.path.basename(filename),
                        video_file,
                        "video/mp4"
                    )
                }

                data = {
                    "chat_id": self.chat_id
                }

                response = requests.post(
                    url,
                    data=data,
                    files=files,
                    proxies=proxies,
                    timeout=300
                )

            log.info(
                "Telegram HTTP status: %d",
                response.status_code
            )

            # HTTP 200
            if response.status_code == 200:

                try:

                    result = response.json()

                except Exception:

                    result = None

                if (
                    isinstance(result, dict)
                    and result.get("ok") is True
                ):

                    log.info(
                        "Telegram video sent successfully: %s",
                        filename
                    )

                    return True

                log.error(
                    "Telegram returned unsuccessful response: %s",
                    result
                )

                return False

            # Telegram API returned an error
            try:

                error_text = response.text

            except Exception:

                error_text = "<cannot read response>"

            log.error(
                "Telegram API error: HTTP %d: %s",
                response.status_code,
                error_text
            )

            return False

        except requests.exceptions.Timeout:

            log.error(
                "Telegram send timeout: %s",
                filename
            )

            return False

        except requests.exceptions.ConnectionError as exc:

            log.error(
                "Telegram connection error: %s",
                exc
            )

            return False

        except requests.exceptions.RequestException as exc:

            log.error(
                "Telegram request error: %s",
                exc
            )

            return False

        except Exception as exc:

            log.exception(
                "Unexpected Telegram send error: %s",
                exc
            )

            return False

    # =========================================================
    # WORKER
    # =========================================================

    def worker(self):

        log.info(
            "Telegram queue worker started"
        )

        while self.running:

            try:

                queue = self.get_queue()

                # -------------------------------------------------
                # Queue is empty
                # -------------------------------------------------

                if not queue:

                    time.sleep(
                        self.check_interval
                    )

                    continue

                # -------------------------------------------------
                # Take first file
                # -------------------------------------------------

                queue_file = queue[0]

                log.info(
                    "Telegram queue item found: %s",
                    queue_file
                )

                # -------------------------------------------------
                # Resolve symbolic link
                # -------------------------------------------------

                filename = os.path.realpath(
                    queue_file
                )

                log.info(
                    "Telegram queue target: %s",
                    filename
                )

                # -------------------------------------------------
                # Check target file
                # -------------------------------------------------

                if not os.path.isfile(filename):

                    log.error(
                        "Broken Telegram queue link:"
                    )

                    log.error(
                        "  Queue: %s",
                        queue_file
                    )

                    log.error(
                        "  Target: %s",
                        filename
                    )

                    # Битый симлинк больше не имеет смысла.
                    self.remove(
                        queue_file
                    )

                    continue

                # -------------------------------------------------
                # Send
                # -------------------------------------------------

                success = self.send_video(
                    filename
                )

                # -------------------------------------------------
                # SUCCESS
                # -------------------------------------------------

                if success:

                    log.info(
                        "Telegram send successful"
                    )

                    # Удаляем ТОЛЬКО симлинк.
                    #
                    # Сам видеофайл в /video остаётся.
                    self.remove(
                        queue_file
                    )

                    continue

                # -------------------------------------------------
                # FAILED
                # -------------------------------------------------

                log.warning(
                    "Telegram send failed:"
                )

                log.warning(
                    "  File remains in queue: %s",
                    queue_file
                )

                log.info(
                    "Retry in %d seconds",
                    self.retry_interval
                )

                # Ждём retry_interval секунд.
                #
                # При этом каждую секунду проверяем
                # self.running, чтобы shutdown не зависел
                # на всю длину retry_interval.
                for _ in range(
                    self.retry_interval
                ):

                    if not self.running:

                        break

                    time.sleep(1)

            except Exception as exc:

                log.exception(
                    "Telegram worker error: %s",
                    exc
                )

                log.info(
                    "Worker retry in %d seconds",
                    self.retry_interval
                )

                for _ in range(
                    self.retry_interval
                ):

                    if not self.running:

                        break

                    time.sleep(1)

        log.info(
            "Telegram queue worker stopped"
        )

    # =========================================================
    # START
    # =========================================================

    def start(self):

        if self.running:

            log.warning(
                "Telegram queue worker is already running"
            )

            return

        self.running = True

        self.thread = threading.Thread(
            target=self.worker,
            name="telegram-worker",
            daemon=True
        )

        self.thread.start()

        log.info(
            "Telegram queue worker started successfully"
        )

    # =========================================================
    # STOP
    # =========================================================

    def stop(self):

        if not self.running:

            return

        log.info(
            "Stopping Telegram queue worker..."
        )

        self.running = False

        if self.thread:

            self.thread.join(
                timeout=5
            )

        self.thread = None

        log.info(
            "Telegram queue worker stopped"
        )

