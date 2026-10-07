#!/usr/bin/env python3

import os
import sys
import time
import signal
import logging
import threading
import subprocess
from datetime import datetime
from urllib.parse import quote

import requests
from onvif import ONVIFCamera

from telegram_queue import TelegramQueue
from video_retention import VideoRetention
from video_web import VideoWebServer


# ============================================================
# CONFIG
# ============================================================

CAMERA_HOST = os.getenv(
    "CAMERA_HOST",
    ""
)

CAMERA_RTSP_PORT = int(
    os.getenv(
        "CAMERA_RTSP_PORT",
        "554"
    )
)

CAMERA_ONVIF_PORT = int(
    os.getenv(
        "CAMERA_ONVIF_PORT",
        "80"
    )
)

CAMERA_USER = os.getenv(
    "CAMERA_USER",
    ""
)

CAMERA_PASSWORD = os.getenv(
    "CAMERA_PASSWORD",
    ""
)

CAMERA_RTSP_PATH = os.getenv(
    "CAMERA_RTSP_PATH",
    "/0"
)

TELEGRAM_BOT_TOKEN = os.getenv(
    "TELEGRAM_BOT_TOKEN",
    ""
)

TELEGRAM_CHAT_ID = os.getenv(
    "TELEGRAM_CHAT_ID",
    ""
)

TELEGRAM_PROXY = os.getenv(
    "TELEGRAM_PROXY",
    ""
)

POST_MOTION_SECONDS = int(
    os.getenv(
        "POST_MOTION_SECONDS",
        "15"
    )
)

MAX_VIDEO_SECONDS = int(
    os.getenv(
        "MAX_VIDEO_SECONDS",
        "300"
    )
)

FFMPEG_MAX_RUNTIME = MAX_VIDEO_SECONDS + 10

VIDEO_DIR = os.getenv(
    "VIDEO_DIR",
    "/video"
)

VIDEO_RETENTION_DAYS = int(
    os.getenv(
        "VIDEO_RETENTION_DAYS",
        "7"
    )
)

VIDEO_RETENTION_SIZE_GB = float(
    os.getenv(
        "VIDEO_RETENTION_SIZE_GB",
        "1"
    )
)

VIDEO_RETENTION_INTERVAL = int(
    os.getenv(
        "VIDEO_RETENTION_INTERVAL",
        "3600"
    )
)


# ============================================================
# FFmpeg settings
# ============================================================

VIDEO_FPS = int(
    os.getenv(
        "VIDEO_FPS",
        "15"
    )
)

VIDEO_PRESET = os.getenv(
    "VIDEO_PRESET",
    "veryfast"
)

VIDEO_CRF = os.getenv(
    "VIDEO_CRF",
    "23"
)


# ============================================================
# ONVIF settings
# ============================================================

ONVIF_PULL_TIMEOUT = int(
    os.getenv(
        "ONVIF_PULL_TIMEOUT",
        "10"
    )
)

# Интервал между попытками переподключения
ONVIF_RECONNECT_DELAY = int(
    os.getenv(
        "ONVIF_RECONNECT_DELAY",
        "5"
    )
)

# Максимальное время непрерывной недоступности ONVIF.
#
# Если камера не отвечает по ONVIF дольше этого времени,
# main.py завершается с кодом 1.
#
# Docker после этого перезапускает контейнер.
ONVIF_MAX_DISCONNECT_TIME = int(
    os.getenv(
        "ONVIF_MAX_DISCONNECT_TIME",
        "60"
    )
)


# ============================================================
# TELEGRAM QUEUE settings
# ============================================================

TELEGRAM_QUEUE_DIR = os.getenv(
    "TELEGRAM_QUEUE_DIR",
    "/video-queue"
)

TELEGRAM_RETRY_INTERVAL = int(
    os.getenv(
        "TELEGRAM_RETRY_INTERVAL",
        "60"
    )
)

TELEGRAM_QUEUE_INTERVAL = int(
    os.getenv(
        "TELEGRAM_QUEUE_INTERVAL",
        "5"
    )
)


# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)

log = logging.getLogger(
    "camera-monitor"
)


# ============================================================
# GLOBAL STATE
# ============================================================

running = True

ffmpeg_process = None
ffmpeg_lock = threading.Lock()

recording_started = None
last_motion_time = None
current_video = None

recording_thread = None


# ============================================================
# SERVICES
# ============================================================

telegram_queue = TelegramQueue(
    queue_dir=TELEGRAM_QUEUE_DIR,
    bot_token=TELEGRAM_BOT_TOKEN,
    chat_id=TELEGRAM_CHAT_ID,
    proxy=TELEGRAM_PROXY,
    retry_interval=TELEGRAM_RETRY_INTERVAL,
    check_interval=TELEGRAM_QUEUE_INTERVAL
)


video_retention = VideoRetention(
    video_dir=VIDEO_DIR,
    queue_dir=TELEGRAM_QUEUE_DIR,
    retention_days=VIDEO_RETENTION_DAYS,
    max_size_gb=VIDEO_RETENTION_SIZE_GB,
    check_interval=VIDEO_RETENTION_INTERVAL
)


video_web = VideoWebServer(
    video_dir=VIDEO_DIR,

    host="0.0.0.0",
    port=8080,

    camera_host=CAMERA_HOST,
    camera_rtsp_port=CAMERA_RTSP_PORT,
    camera_rtsp_path=CAMERA_RTSP_PATH,
    camera_user=CAMERA_USER,
    camera_password=CAMERA_PASSWORD,

    snapshot_timeout=10
)

# ============================================================
# RTSP
# ============================================================

def build_rtsp_url():

    user = quote(
        CAMERA_USER,
        safe=""
    )

    password = quote(
        CAMERA_PASSWORD,
        safe=""
    )

    return (
        f"rtsp://{user}:{password}"
        f"@{CAMERA_HOST}:{CAMERA_RTSP_PORT}"
        f"{CAMERA_RTSP_PATH}"
    )


# ============================================================
# FFMPEG
# ============================================================

def start_recording():

    global ffmpeg_process
    global recording_started
    global current_video

    with ffmpeg_lock:

        if ffmpeg_process is not None:

            if ffmpeg_process.poll() is None:

                log.debug(
                    "Recording is already running"
                )

                return True

            ffmpeg_process = None

        os.makedirs(
            VIDEO_DIR,
            exist_ok=True
        )

        timestamp = datetime.now().strftime(
            "%Y-%m-%d_%H-%M-%S"
        )

        filename = os.path.join(
            VIDEO_DIR,
            f"motion_{timestamp}.mp4"
        )

        rtsp_url = build_rtsp_url()

        log.info(
            "Starting video recording"
        )

        log.info(
            "Video file: %s",
            filename
        )

        command = [
            "timeout",
            "-k", "2",
            str(FFMPEG_MAX_RUNTIME),

            "ffmpeg",

            "-hide_banner",
            "-loglevel", "warning",

            # RTSP
            "-rtsp_transport", "tcp",

            "-i",
            rtsp_url,

            # Video
            "-map", "0:v:0",
            "-c:v", "copy",

            # Audio
            "-map", "0:a?",
            "-c:a", "aac",
            "-b:a", "64k",

            # Fast start
            "-movflags", "+faststart",

            # Maximum recording length
            "-t", str(MAX_VIDEO_SECONDS),

            # Output
            "-y",
            filename
        ]

        log.debug(
            "FFmpeg command: %s",
            " ".join(command)
        )

        try:

            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1
            )

        except Exception as exc:

            log.error(
                "Cannot start ffmpeg: %s",
                exc
            )

            return False

        ffmpeg_process = process

        recording_started = time.monotonic()

        current_video = filename

        log.info(
            "Recording started, PID=%d",
            process.pid
        )

        thread = threading.Thread(
            target=monitor_ffmpeg,
            args=(process, filename),
            daemon=True
        )

        thread.start()

        return True


def monitor_ffmpeg(
    process,
    filename
):

    global ffmpeg_process
    global recording_started
    global current_video

    try:

        stderr = process.stderr

        if stderr is not None:

            for line in stderr:

                line = line.strip()

                if line:

                    log.warning(
                        "ffmpeg: %s",
                        line
                    )

    except Exception as exc:

        log.debug(
            "ffmpeg output reader error: %s",
            exc
        )

    return_code = process.wait()

    log.info(
        "ffmpeg finished, exit code=%s",
        return_code
    )

    with ffmpeg_lock:

        if ffmpeg_process is process:

            ffmpeg_process = None

        recording_started = None
        current_video = None

    if return_code != 0:

        log.error(
            "Video recording failed: %s",
            filename
        )

        if os.path.exists(filename):

            try:

                os.remove(filename)

            except Exception:

                pass

        return

    if not os.path.exists(filename):

        log.error(
            "Video file does not exist: %s",
            filename
        )

        return

    try:

        size = os.path.getsize(
            filename
        )

    except Exception:

        size = 0

    if size < 1024:

        log.error(
            "Video file is too small: %s",
            filename
        )

        try:

            os.remove(filename)

        except Exception:

            pass

        return

    log.info(
        "Video recording completed: %.2f MB",
        size / 1024 / 1024
    )

    # --------------------------------------------------------
    # Add video to Telegram queue
    # --------------------------------------------------------

    telegram_queue.add(
        filename
    )


def stop_recording():

    global ffmpeg_process

    with ffmpeg_lock:

        process = ffmpeg_process

    if process is None:

        return

    if process.poll() is not None:

        return

    log.info(
        "Stopping video recording"
    )

    # --------------------------------------------------------
    # Graceful FFmpeg shutdown
    # --------------------------------------------------------

    try:

        if process.stdin:

            process.stdin.write("q\n")
            process.stdin.flush()

            log.info(
                "Sent quit command to ffmpeg"
            )

    except Exception as exc:

        log.warning(
            "Cannot send quit command to ffmpeg: %s",
            exc
        )

    # --------------------------------------------------------
    # Wait for graceful shutdown
    # --------------------------------------------------------

    try:

        process.wait(
            timeout=15
        )

        log.info(
            "FFmpeg stopped gracefully"
        )

        return

    except subprocess.TimeoutExpired:

        log.warning(
            "FFmpeg did not stop within 15 seconds"
        )

    # --------------------------------------------------------
    # Terminate
    # --------------------------------------------------------

    try:

        process.terminate()

        process.wait(
            timeout=5
        )

        log.info(
            "FFmpeg terminated"
        )

        return

    except subprocess.TimeoutExpired:

        log.warning(
            "FFmpeg did not terminate, killing"
        )

    except Exception as exc:

        log.warning(
            "FFmpeg terminate error: %s",
            exc
        )

    # --------------------------------------------------------
    # Kill
    # --------------------------------------------------------

    try:

        process.kill()

        process.wait()

        log.warning(
            "FFmpeg killed"
        )

    except Exception as exc:

        log.error(
            "Cannot kill ffmpeg: %s",
            exc
        )


# ============================================================
# MOTION
# ============================================================

def handle_motion(
    motion
):

    global last_motion_time

    now = time.monotonic()

    with ffmpeg_lock:

        process = ffmpeg_process

        if process is not None:

            pid = process.pid

            running_ffmpeg = (
                process.poll() is None
            )

        else:

            pid = None
            running_ffmpeg = False

    # --------------------------------------------------------
    # MOTION ON
    # --------------------------------------------------------

    if motion:

        last_motion_time = now

        log.info(
            "Motion detected: "
            "ffmpeg_pid=%s, recording=%s",
            pid,
            running_ffmpeg
        )

        if not running_ffmpeg:

            log.info(
                "No active recording, starting ffmpeg"
            )

            start_recording()

        else:

            log.info(
                "Recording already active, "
                "PID=%s, extending recording",
                pid
            )

    # --------------------------------------------------------
    # MOTION OFF
    # --------------------------------------------------------

    else:

        log.info(
            "Motion stopped: "
            "ffmpeg_pid=%s, recording=%s",
            pid,
            running_ffmpeg
        )

        if last_motion_time is None:

            last_motion_time = now

            log.info(
                "Post-motion timer started"
            )

#################

def handle_motion111(
    motion
):

    global last_motion_time

    now = time.monotonic()

    if motion:

        last_motion_time = now

        log.info(
            "Motion detected"
        )

        with ffmpeg_lock:

            process = ffmpeg_process

        if (
            process is None
            or process.poll() is not None
        ):

            start_recording()

        else:

            log.debug(
                "Recording already active"
            )

    else:

        log.info(
            "Motion stopped"
        )

        if last_motion_time is None:

            last_motion_time = now


# ============================================================
# RECORDING WATCHDOG
# ============================================================

def recording_watchdog():

    global last_motion_time

    while running:

        try:

            with ffmpeg_lock:

                process = ffmpeg_process

            if process is None:

                time.sleep(1)

                continue

            if process.poll() is not None:

                time.sleep(1)

                continue

            # ------------------------------------------------
            # Maximum recording time
            # ------------------------------------------------

            with ffmpeg_lock:

                started = recording_started

            if started is not None:

                elapsed = (
                    time.monotonic()
                    - started
                )

                if elapsed >= MAX_VIDEO_SECONDS:

                    log.info(
                        "Maximum video duration reached: %d sec",
                        MAX_VIDEO_SECONDS
                    )

                    stop_recording()

                    last_motion_time = None

                    time.sleep(1)

                    continue

            # ------------------------------------------------
            # Post-motion timeout
            # ------------------------------------------------

            if last_motion_time is not None:

                elapsed_motion = (
                    time.monotonic()
                    - last_motion_time
                )

                if elapsed_motion >= POST_MOTION_SECONDS:

                    log.info(
                        "Post-motion timeout reached: %d sec",
                        POST_MOTION_SECONDS
                    )

                    stop_recording()

                    last_motion_time = None

        except Exception as exc:

            log.error(
                "Watchdog error: %s",
                exc
            )

        time.sleep(1)


# ============================================================
# ONVIF EVENT PARSER
# ============================================================

def extract_motion_from_event(
    notification
):

    try:

        message = getattr(
            notification,
            "Message",
            None
        )

        if message is None:

            return None

        element = getattr(
            message,
            "_value_1",
            None
        )

        if element is None:

            return None

        for node in element.iter():

            if not node.tag.endswith(
                "SimpleItem"
            ):

                continue

            name = node.attrib.get(
                "Name"
            )

            value = node.attrib.get(
                "Value"
            )

            if name != "IsMotion":

                continue

            if value is None:

                continue

            value = value.lower().strip()

            if value == "true":

                return True

            if value == "false":

                return False

    except Exception as exc:

        log.warning(
            "Cannot parse ONVIF event: %s",
            exc
        )

    return None


# ============================================================
# ONVIF
# ============================================================

def onvif_monitor():

    log.info(
        "Connecting to ONVIF %s:%d...",
        CAMERA_HOST,
        CAMERA_ONVIF_PORT
    )

    # --------------------------------------------------------
    # Время начала непрерывной потери ONVIF
    #
    # None = соединение работает
    # число = timestamp начала проблемы
    # --------------------------------------------------------

    disconnect_start_time = None

    while running:

        camera = None
        pullpoint = None
        events = None

        try:

            # ------------------------------------------------
            # Connect
            # ------------------------------------------------

            camera = ONVIFCamera(
                CAMERA_HOST,
                CAMERA_ONVIF_PORT,
                CAMERA_USER,
                CAMERA_PASSWORD
            )

            log.info(
                "ONVIF connection successful"
            )

            # ------------------------------------------------
            # Event service
            # ------------------------------------------------

            events = (
                camera.create_events_service()
            )

            log.info(
                "ONVIF Event service created"
            )

            # ------------------------------------------------
            # Event properties
            # ------------------------------------------------

            try:

                properties = (
                    events.GetEventProperties()
                )

                log.info(
                    "ONVIF Event service is available"
                )

                if getattr(
                    properties,
                    "FixedTopicSet",
                    False
                ):

                    log.info(
                        "ONVIF FixedTopicSet: enabled"
                    )

            except Exception as exc:

                log.warning(
                    "GetEventProperties failed: %s",
                    exc
                )

            # ------------------------------------------------
            # PullPoint subscription
            # ------------------------------------------------

            log.info(
                "Creating ONVIF PullPoint subscription..."
            )

            subscription = (
                events.CreatePullPointSubscription(
                    {
                        "InitialTerminationTime":
                            "PT1H"
                    }
                )
            )

            address = (
                subscription
                .SubscriptionReference
                .Address
            )

            log.info(
                "PullPoint subscription created"
            )

            log.info(
                "PullPoint address: %s",
                address
            )

            # ------------------------------------------------
            # PullPoint service
            # ------------------------------------------------

            pullpoint = (
                camera.create_pullpoint_service(
                    address
                )
            )

            log.info(
                "ONVIF motion monitoring started"
            )

            # ------------------------------------------------
            # Успешно восстановили ONVIF
            #
            # Сбрасываем таймер потери связи.
            # ------------------------------------------------

            if disconnect_start_time is not None:

                disconnected_for = (
                    time.monotonic()
                    - disconnect_start_time
                )

                log.info(
                    "ONVIF connection restored after %.1f seconds",
                    disconnected_for
                )

                disconnect_start_time = None

            # ------------------------------------------------
            # Event loop
            # ------------------------------------------------

            while running:

                try:

                    response = (
                        pullpoint.PullMessages(
                            {
                                "Timeout":
                                    f"PT{ONVIF_PULL_TIMEOUT}S",

                                "MessageLimit":
                                    10
                            }
                        )
                    )

                    # ------------------------------------------------
                    # Если PullMessages успешно отработал,
                    # считаем ONVIF доступным.
                    #
                    # Это важно, например, если камера
                    # восстановилась после кратковременного сбоя.
                    # ------------------------------------------------

                    if disconnect_start_time is not None:

                        disconnected_for = (
                            time.monotonic()
                            - disconnect_start_time
                        )

                        log.info(
                            "ONVIF connection restored after %.1f seconds",
                            disconnected_for
                        )

                        disconnect_start_time = None

                    notifications = getattr(
                        response,
                        "NotificationMessage",
                        None
                    )

                    if not notifications:

                        # Задержка, снижающая нагрузку на CPU
                        time.sleep(1)

                        continue

                    if not isinstance(
                        notifications,
                        list
                    ):

                        notifications = [
                            notifications
                        ]

                    log.info(
                        "Received %d ONVIF event(s)",
                        len(notifications)
                    )

                    for notification in notifications:

                        motion = (
                            extract_motion_from_event(
                                notification
                            )
                        )

                        if motion is None:

                            continue

                        if motion:

                            handle_motion(
                                True
                            )

                        else:

                            handle_motion(
                                False
                            )

                except Exception as exc:

                    # ------------------------------------------------
                    # PullMessages потерял соединение.
                    # Выходим из внутреннего цикла и переходим
                    # к переподключению.
                    # ------------------------------------------------

                    log.error(
                        "ONVIF PullMessages error: %s",
                        exc
                    )

                    break

        except Exception as exc:

            log.error(
                "ONVIF connection error: %s",
                exc
            )

        finally:

            # ------------------------------------------------
            # Обязательно уничтожаем ссылки на старые
            # ONVIF-объекты перед следующим подключением.
            # ------------------------------------------------

            pullpoint = None
            events = None
            camera = None

        if not running:

            break

        # ====================================================
        # ONVIF CONNECTION LOST
        # ====================================================

        now = time.monotonic()

        if disconnect_start_time is None:

            disconnect_start_time = now

            log.error(
                "ONVIF connection lost"
            )

            log.error(
                "Starting disconnect timer: %d seconds",
                ONVIF_MAX_DISCONNECT_TIME
            )

        else:

            disconnected_for = (
                now
                - disconnect_start_time
            )

            log.error(
                "ONVIF unavailable for %.1f seconds",
                disconnected_for
            )

        # ----------------------------------------------------
        # Проверяем, сколько времени камера недоступна.
        # ----------------------------------------------------

        disconnected_for = (
            now
            - disconnect_start_time
        )

        if disconnected_for >= ONVIF_MAX_DISCONNECT_TIME:

            log.critical(
                "ONVIF unavailable for %d seconds",
                ONVIF_MAX_DISCONNECT_TIME
            )

            log.critical(
                "Terminating application. "
                "Docker should restart the container."
            )

            # ------------------------------------------------
            # Перед завершением пытаемся корректно завершить
            # текущую запись.
            # ------------------------------------------------

            stop_recording()

            # ------------------------------------------------
            # ВАЖНО:
            #
            # Здесь не вызываем shutdown(), потому что shutdown()
            # останавливает все сервисы, включая TelegramQueue.
            #
            # Но перед выходом нам желательно дать потокам
            # немного времени завершиться.
            # ------------------------------------------------

            time.sleep(1)

            sys.exit(1)

        # ----------------------------------------------------
        # Пока лимит не достигнут — пробуем подключиться снова.
        # ----------------------------------------------------

        log.info(
            "ONVIF reconnect in %d seconds...",
            ONVIF_RECONNECT_DELAY
        )

        time.sleep(
            ONVIF_RECONNECT_DELAY
        )


# ============================================================
# SHUTDOWN
# ============================================================

def shutdown(
    signum=None,
    frame=None
):

    global running

    if not running:

        return

    log.info(
        "Stopping camera monitor..."
    )

    running = False

    stop_recording()

    try:

        telegram_queue.stop()

    except Exception as exc:

        log.warning(
            "Telegram queue stop error: %s",
            exc
        )

    try:

        video_retention.stop()

    except Exception as exc:

        log.warning(
            "Video retention stop error: %s",
            exc
        )

    try:

        video_web.stop()

    except Exception as exc:

        log.warning(
            "Video web stop error: %s",
            exc
        )


# ============================================================
# VALIDATION
# ============================================================

def validate_config():

    errors = []

    if not CAMERA_USER:

        errors.append(
            "CAMERA_USER"
        )

    if not CAMERA_PASSWORD:

        errors.append(
            "CAMERA_PASSWORD"
        )

    if not TELEGRAM_BOT_TOKEN:

        errors.append(
            "TELEGRAM_BOT_TOKEN"
        )

    if not TELEGRAM_CHAT_ID:

        errors.append(
            "TELEGRAM_CHAT_ID"
        )

    if errors:

        log.error(
            "Missing environment variables: %s",
            ", ".join(errors)
        )

        return False

    return True


# ============================================================
# MAIN
# ============================================================

def main():

    log.info(
        "========================================"
    )

    log.info(
        "Camera Monitor"
    )

    log.info(
        "========================================"
    )

    log.info(
        "Camera: %s:%d",
        CAMERA_HOST,
        CAMERA_RTSP_PORT
    )

    log.info(
        "RTSP path: %s",
        CAMERA_RTSP_PATH
    )

    log.info(
        "ONVIF: %s:%d",
        CAMERA_HOST,
        CAMERA_ONVIF_PORT
    )

    log.info(
        "Telegram chat: %s",
        TELEGRAM_CHAT_ID
    )

    if TELEGRAM_PROXY:

        log.info(
            "Telegram proxy: enabled"
        )

    else:

        log.info(
            "Telegram proxy: disabled"
        )

    log.info(
        "Post motion: %d seconds",
        POST_MOTION_SECONDS
    )

    log.info(
        "Maximum video: %d seconds",
        MAX_VIDEO_SECONDS
    )

    log.info(
        "FFmpeg maximum runtime: %d seconds",
        FFMPEG_MAX_RUNTIME
    )

    log.info(
        "Video directory: %s",
        VIDEO_DIR
    )

    log.info(
        "Video retention: %d days",
        VIDEO_RETENTION_DAYS
    )

    log.info(
        "Video retention size limit: %.2f GB",
        VIDEO_RETENTION_SIZE_GB
    )

    log.info(
        "ONVIF reconnect delay: %d seconds",
        ONVIF_RECONNECT_DELAY
    )

    log.info(
        "ONVIF maximum disconnect time: %d seconds",
        ONVIF_MAX_DISCONNECT_TIME
    )

    log.info(
        "========================================"
    )

    # --------------------------------------------------------
    # Validate
    # --------------------------------------------------------

    if not validate_config():

        sys.exit(1)

    os.makedirs(
        VIDEO_DIR,
        exist_ok=True
    )

    # --------------------------------------------------------
    # Signals
    # --------------------------------------------------------

    signal.signal(
        signal.SIGINT,
        shutdown
    )

    signal.signal(
        signal.SIGTERM,
        shutdown
    )

    # --------------------------------------------------------
    # Recording watchdog
    # --------------------------------------------------------

    watchdog = threading.Thread(
        target=recording_watchdog,
        daemon=True
    )

    watchdog.start()

    # --------------------------------------------------------
    # Start Telegram queue
    # --------------------------------------------------------

    telegram_queue.start()

    # --------------------------------------------------------
    # Start video retention
    # --------------------------------------------------------

    video_retention.start()

    # --------------------------------------------------------
    # Start web interface
    # --------------------------------------------------------

    video_web.start()

    # --------------------------------------------------------
    # ONVIF
    # --------------------------------------------------------

    try:

        onvif_monitor()

    except KeyboardInterrupt:

        log.info(
            "Keyboard interrupt received"
        )

    except SystemExit:

        # ----------------------------------------------------
        # Это ожидаемый путь при длительной потере ONVIF.
        #
        # Важно:
        # не превращаем sys.exit(1) в обычное завершение.
        # Код 1 должен дойти до Docker.
        # ----------------------------------------------------

        log.critical(
            "Camera monitor terminating"
        )

        raise

    except Exception as exc:

        log.critical(
            "Fatal application error: %s",
            exc
        )

        raise

    finally:

        # ----------------------------------------------------
        # При обычном SIGTERM/SIGINT здесь будет shutdown().
        #
        # При sys.exit(1) shutdown() также вызывается,
        # но код завершения сохраняется равным 1.
        # ----------------------------------------------------

        shutdown()

    log.info(
        "Camera monitor stopped"
    )


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":

    main()

