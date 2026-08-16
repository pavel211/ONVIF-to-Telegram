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


# ============================================================
# CONFIG
# ============================================================

CAMERA_HOST = os.getenv(
    "CAMERA_HOST",
    "10.124.180.25"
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

# FFmpeg settings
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

# ONVIF PullMessages timeout
ONVIF_PULL_TIMEOUT = int(
    os.getenv(
        "ONVIF_PULL_TIMEOUT",
        "10"
    )
)

# How often to reconnect after ONVIF error
ONVIF_RECONNECT_DELAY = int(
    os.getenv(
        "ONVIF_RECONNECT_DELAY",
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
# TELEGRAM
# ============================================================

def telegram_session():

    session = requests.Session()

    if TELEGRAM_PROXY:

        session.proxies.update({
            "http": TELEGRAM_PROXY,
            "https": TELEGRAM_PROXY
        })

    return session


def telegram_send_video(filename):

    if not TELEGRAM_BOT_TOKEN:
        log.error(
            "TELEGRAM_BOT_TOKEN is not configured"
        )
        return False

    if not TELEGRAM_CHAT_ID:
        log.error(
            "TELEGRAM_CHAT_ID is not configured"
        )
        return False

    url = (
        "https://api.telegram.org/bot"
        f"{TELEGRAM_BOT_TOKEN}/sendVideo"
    )

    try:

        log.info(
            "Sending video to Telegram: %s",
            filename
        )

        file_size = os.path.getsize(
            filename
        )

        log.info(
            "Video size: %.2f MB",
            file_size / 1024 / 1024
        )

        with open(
            filename,
            "rb"
        ) as video_file:

            response = telegram_session().post(
                url,
                data={
                    "chat_id": TELEGRAM_CHAT_ID,
                    "supports_streaming": "true"
                },
                files={
                    "video": (
                        os.path.basename(filename),
                        video_file,
                        "video/mp4"
                    )
                },
                timeout=300
            )

        if response.ok:

            result = response.json()

            if result.get("ok"):

                log.info(
                    "Telegram: video sent successfully"
                )

                return True

            log.error(
                "Telegram API error: %s",
                result
            )

            return False

        log.error(
            "Telegram HTTP error: %s %s",
            response.status_code,
            response.text
        )

        return False

    except Exception as exc:

        log.error(
            "Telegram send error: %s",
            exc
        )

        return False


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
            "ffmpeg",

            "-hide_banner",
            "-loglevel", "warning",

            # RTSP
            "-rtsp_transport", "tcp",

            "-i",
            rtsp_url,

            # Video - DON'T re-encode
            "-map", "0:v:0",
            "-c:v", "copy",

            # Audio
            # Camera sends PCM μ-law.
            # MP4 requires a compatible codec.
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

    # Send asynchronously so ONVIF monitoring
    # does not stop while Telegram is uploading.
    thread = threading.Thread(
        target=send_and_cleanup,
        args=(filename,),
        daemon=True
    )

    thread.start()


def send_and_cleanup(filename):

    success = telegram_send_video(
        filename
    )

    if success:

        try:

            os.remove(
                filename
            )

            log.info(
                "Temporary video removed: %s",
                filename
            )

        except Exception as exc:

            log.warning(
                "Cannot remove video %s: %s",
                filename,
                exc
            )

    else:

        log.error(
            "Video was not sent to Telegram: %s",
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
    # First try graceful FFmpeg shutdown.
    #
    # Sending "q" is the correct way to tell FFmpeg
    # to finish the current output file.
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
    # Second attempt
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
    # Last resort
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

        # Do not stop immediately.
        # Keep recording for POST_MOTION_SECONDS.
        if last_motion_time is None:

            last_motion_time = now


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
# ONVIF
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

        # Look for:
        #
        # <tt:SimpleItem
        #     Name="IsMotion"
        #     Value="true"/>
        #

        for node in element.iter():

            # Namespace independent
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


def onvif_monitor():

    log.info(
        "Connecting to ONVIF %s:%d...",
        CAMERA_HOST,
        CAMERA_ONVIF_PORT
    )

    while running:

        camera = None
        pullpoint = None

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
            # Properties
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
            # Event loop
            # ------------------------------------------------

            while running:

                try:

                    response = (
                        pullpoint.PullMessages(
                            {
                                "Timeout":
                                    f"PT{ONVIF_PULL_TIMEOUT}S",
                                "MessageLimit": 10
                            }
                        )
                    )

                    notifications = getattr(
                        response,
                        "NotificationMessage",
                        None
                    )

                    if not notifications:
                        time.sleep(0.5)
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

            pullpoint = None
            camera = None

        if running:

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
# Clear
# ============================================================

def cleanup_old_videos():

    if VIDEO_RETENTION_DAYS <= 0:

        log.info(
            "Video cleanup disabled"
        )

        return

    if not os.path.isdir(VIDEO_DIR):

        return

    now = time.time()

    max_age = (
        VIDEO_RETENTION_DAYS
        * 24
        * 60
        * 60
    )

    deleted = 0

    try:

        for filename in os.listdir(VIDEO_DIR):

            # Удаляем только наши видео
            if not filename.startswith(
                "motion_"
            ):

                continue

            if not filename.endswith(
                ".mp4"
            ):

                continue

            path = os.path.join(
                VIDEO_DIR,
                filename
            )

            if not os.path.isfile(path):

                continue

            try:

                age = (
                    now
                    - os.path.getmtime(path)
                )

                if age > max_age:

                    size = os.path.getsize(
                        path
                    )

                    os.remove(
                        path
                    )

                    deleted += 1

                    log.info(
                        "Deleted old video: %s "
                        "(%.2f MB, %.1f days old)",
                        filename,
                        size / 1024 / 1024,
                        age / 86400
                    )

            except Exception as exc:

                log.warning(
                    "Cannot delete %s: %s",
                    path,
                    exc
                )

    except Exception as exc:

        log.error(
            "Video cleanup error: %s",
            exc
        )

        return

    if deleted:

        log.info(
            "Video cleanup completed: "
            "%d old file(s) deleted",
            deleted
        )

    else:

        log.debug(
            "Video cleanup completed: "
            "no old files"
        )

def cleanup_worker():

    # Сразу чистим при запуске
    cleanup_old_videos()

    # Затем раз в час
    while running:

        for _ in range(3600):

            if not running:

                return

            time.sleep(1)

        if running:

            cleanup_old_videos()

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
        "Video directory: %s",
        VIDEO_DIR
    )

    log.info(
        "========================================"
    )

    if not validate_config():

        sys.exit(1)

    os.makedirs(
        VIDEO_DIR,
        exist_ok=True
    )


    log.info(
        "Video retention: %d days",
        VIDEO_RETENTION_DAYS
    )

    cleanup_thread = threading.Thread(
        target=cleanup_worker,
        daemon=True
    )

    cleanup_thread.start()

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
    # Watchdog
    # --------------------------------------------------------

    watchdog = threading.Thread(
        target=recording_watchdog,
        daemon=True
    )

    watchdog.start()

    # --------------------------------------------------------
    # ONVIF
    # --------------------------------------------------------

    try:

        onvif_monitor()

    except KeyboardInterrupt:

        pass

    finally:

        shutdown()

    log.info(
        "Camera monitor stopped"
    )


if __name__ == "__main__":

    main()

