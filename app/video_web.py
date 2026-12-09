import os
import signal
import mimetypes
import logging
import threading
import subprocess
import tempfile
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, unquote, quote


logger = logging.getLogger("camera-monitor.web")


class VideoWebServer:

    def __init__(
        self,
        video_dir,
        host="0.0.0.0",
        port=8080,
        camera_host=None,
        camera_rtsp_port=554,
        camera_rtsp_path="/0",
        camera_user="",
        camera_password="",
        snapshot_timeout=10
    ):
        self.video_dir = os.path.abspath(video_dir)

        self.host = host
        self.port = int(port)

        # --------------------------------------------------------
        # Camera / snapshot
        # --------------------------------------------------------

        self.camera_host = camera_host
        self.camera_rtsp_port = int(camera_rtsp_port)
        self.camera_rtsp_path = camera_rtsp_path
        self.camera_user = camera_user
        self.camera_password = camera_password

        self.snapshot_timeout = int(
            snapshot_timeout
        )

        self.snapshot_lock = threading.Lock()

        self.server = None
        self.thread = None

        os.makedirs(
            self.video_dir,
            exist_ok=True
        )

        logger.info(
            "Video web server initialized"
        )

        logger.info(
            "Video directory: %s",
            self.video_dir
        )

        logger.info(
            "Web server: %s:%s",
            self.host,
            self.port
        )

        if self.camera_host:

            logger.info(
                "Snapshot camera: %s:%d",
                self.camera_host,
                self.camera_rtsp_port
            )

            logger.info(
                "Snapshot RTSP path: %s",
                self.camera_rtsp_path
            )

            logger.info(
                "Snapshot timeout: %d sec",
                self.snapshot_timeout
            )

    # ============================================================
    # RTSP URL
    # ============================================================

    def build_rtsp_url(self):

        from urllib.parse import quote

        user = quote(
            self.camera_user,
            safe=""
        )

        password = quote(
            self.camera_password,
            safe=""
        )

        return (
            f"rtsp://{user}:{password}"
            f"@{self.camera_host}:{self.camera_rtsp_port}"
            f"{self.camera_rtsp_path}"
        )

    # ============================================================
    # SNAPSHOT
    # ============================================================

    def create_snapshot(self):
        if not self.camera_host:
            logger.error("Cannot create snapshot: camera_host is not configured")
            return None

        rtsp_url = self.build_rtsp_url()
        # Таймаут на уровне сокета ffmpeg (в микросекундах) делаем чуть меньше общего
        rw_timeout_us = max(1, self.snapshot_timeout - 2) * 1_000_000

        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel", "error",
            "-rtsp_transport", "tcp",
            "-timeout", str(rw_timeout_us),  # В свежем ffmpeg (Alpine) используется -timeout ДО -i
            "-i", rtsp_url,
            "-map", "0:v:0",
            "-frames:v", "1",
            "-f", "image2pipe",
            "-vcodec", "mjpeg",
            "-q:v", "2",
            "pipe:1"
        ]

        logger.info("Creating camera snapshot")
        proc = None
        try:
            proc = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True  # Создаем отдельную группу процессов
            )
            stdout_data, stderr_data = proc.communicate(timeout=self.snapshot_timeout)

        except subprocess.TimeoutExpired:
            logger.warning("Snapshot ffmpeg timeout after %d seconds", self.snapshot_timeout)
            if proc:
                # Гарантированно убиваем всю группу процессов ffmpeg
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
            return None

        except Exception as exc:
            logger.error("Cannot start snapshot ffmpeg: %s", exc)
            if proc:
                proc.kill()
                proc.wait()
            return None

        if proc.returncode != 0:
            error_text = stderr_data.decode("utf-8", errors="replace").strip() if stderr_data else ""
            logger.error("Snapshot ffmpeg failed, exit code=%s: %s", proc.returncode, error_text)
            return None

        if not stdout_data or len(stdout_data) < 100:
            logger.error("Snapshot data is too small: %d bytes", len(stdout_data) if stdout_data else 0)
            return None

        logger.info("Camera snapshot created: %.1f KB", len(stdout_data) / 1024)
        return stdout_data

# ----------------------------------------------

    def create_snapshot_OLD(self):

        if not self.camera_host:

            logger.error(
                "Cannot create snapshot: camera_host is not configured"
            )

            return None

        rtsp_url = self.build_rtsp_url()

        fd = None
        snapshot_path = None

        try:

            # ----------------------------------------------------
            # Temporary JPEG
            # ----------------------------------------------------

            fd, snapshot_path = tempfile.mkstemp(
                prefix="camera_snapshot_",
                suffix=".jpg"
            )

            os.close(fd)

            fd = None

            # ----------------------------------------------------
            # FFmpeg
            #
            # Берем один кадр из RTSP.
            # Аналогично предыдущей логике:
            # RTSP over TCP.
            # ----------------------------------------------------

            command = [

                "timeout",
                "-k", "2",
                "10",

                "ffmpeg",

                "-hide_banner",
                "-loglevel", "error",

                "-rtsp_transport", "tcp",

                "-i",
                rtsp_url,

                # Только видео
                "-map", "0:v:0",

                # Один кадр
                "-frames:v", "1",

                # JPEG
                "-q:v", "2",

                # Не ждать бесконечно
                "-timeout",
                str(self.snapshot_timeout * 1000000),

                "-y",

                snapshot_path
            ]

            logger.info(
                "Creating camera snapshot"
            )

            logger.debug(
                "Snapshot ffmpeg command: %s",
                " ".join(command)
            )

            try:

                process = subprocess.run(
                    command,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=self.snapshot_timeout
                )

            except subprocess.TimeoutExpired:

                logger.warning(
                    "Snapshot ffmpeg timeout after %d seconds",
                    self.snapshot_timeout
                )

                return None

            except Exception as exc:

                logger.error(
                    "Cannot start snapshot ffmpeg: %s",
                    exc
                )

                return None

            if process.returncode != 0:

                error_text = (
                    process.stderr.strip()
                    if process.stderr
                    else ""
                )

                logger.error(
                    "Snapshot ffmpeg failed, "
                    "exit code=%s: %s",
                    process.returncode,
                    error_text
                )

                return None

            # ----------------------------------------------------
            # Check JPEG
            # ----------------------------------------------------

            if not os.path.isfile(snapshot_path):

                logger.error(
                    "Snapshot file was not created"
                )

                return None

            try:

                size = os.path.getsize(
                    snapshot_path
                )

            except OSError:

                size = 0

            if size < 100:

                logger.error(
                    "Snapshot file is too small: %d bytes",
                    size
                )

                return None

            logger.info(
                "Camera snapshot created: %.1f KB",
                size / 1024
            )

            # ----------------------------------------------------
            # Read image into memory.
            #
            # После этого временный файл можно удалить.
            # ----------------------------------------------------

            with open(
                snapshot_path,
                "rb"
            ) as f:

                data = f.read()

            return data

        except Exception as exc:

            logger.error(
                "Snapshot error: %s",
                exc
            )

            return None

        finally:

            if fd is not None:

                try:
                    os.close(fd)
                except Exception:
                    pass

            if snapshot_path:

                try:

                    if os.path.exists(
                        snapshot_path
                    ):

                        os.remove(
                            snapshot_path
                        )

                except Exception as exc:

                    logger.debug(
                        "Cannot remove temporary snapshot: %s",
                        exc
                    )

    # ============================================================
    # START
    # ============================================================

    def start(self):

        if self.server is not None:

            logger.warning(
                "Video web server already running"
            )

            return

        video_dir = self.video_dir

        parent = self

        class Handler(BaseHTTPRequestHandler):

            # ----------------------------------------------------
            # Logging
            # ----------------------------------------------------

            def log_message(
                self,
                format,
                *args
            ):

                logger.info(
                    "HTTP %s - %s",
                    self.address_string(),
                    format % args
                )

            # ----------------------------------------------------
            # Security
            # ----------------------------------------------------

            def safe_path(
                self,
                filename
            ):
                """
                Проверяет, что файл находится внутри video_dir.
                """

                filename = unquote(
                    filename
                )

                # Убираем начальный /
                filename = filename.lstrip(
                    "/"
                )

                path = os.path.abspath(
                    os.path.join(
                        video_dir,
                        filename
                    )
                )

                try:

                    if os.path.commonpath(
                        [
                            path,
                            video_dir
                        ]
                    ) != video_dir:

                        return None

                except ValueError:

                    return None

                return path

            # ----------------------------------------------------
            # GET
            # ----------------------------------------------------

            def do_GET(self):

                parsed = urlparse(
                    self.path
                )

                path = parsed.path

                # ------------------------------------------------
                # Главная страница
                # ------------------------------------------------

                if (
                    path == "/"
                    or path == "/index.html"
                ):

                    self.send_index()

                    return

                # ------------------------------------------------
                # Snapshot
                # ------------------------------------------------

                if path == "/snapshot":

                    self.send_snapshot()

                    return

                # ------------------------------------------------
                # Страница просмотра
                # ------------------------------------------------

                if path.startswith(
                    "/watch/"
                ):

                    filename = path[
                        len("/watch/"):
                    ]

                    if not filename:

                        self.send_error(
                            404
                        )

                        return

                    self.send_watch_page(
                        filename
                    )

                    return

                # ------------------------------------------------
                # Скачивание
                # ------------------------------------------------

                if path.startswith(
                    "/download/"
                ):

                    filename = path[
                        len("/download/"):
                    ]

                    if not filename:

                        self.send_error(
                            404
                        )

                        return

                    self.send_video(
                        filename,
                        download=True
                    )

                    return

                # ------------------------------------------------
                # Само видео
                # ------------------------------------------------

                if path.startswith(
                    "/video/"
                ):

                    filename = path[
                        len("/video/"):
                    ]

                    if not filename:

                        self.send_error(
                            404
                        )

                        return

                    self.send_video(
                        filename,
                        download=False
                    )

                    return

                # ------------------------------------------------
                # CSS
                # ------------------------------------------------

                if path == "/style.css":

                    self.send_css()

                    return

                self.send_error(
                    404
                )

            # ----------------------------------------------------
            # HEAD
            # ----------------------------------------------------

            def do_HEAD(
                self
            ):

                parsed = urlparse(
                    self.path
                )

                path = parsed.path

                if path.startswith(
                    "/video/"
                ):

                    filename = path[
                        len("/video/"):
                    ]

                    if not filename:

                        self.send_error(
                            404
                        )

                        return

                    self.send_video(
                        filename,
                        download=False,
                        head_only=True
                    )

                    return

                self.send_error(
                    404
                )

            # ----------------------------------------------------
            # SNAPSHOT HTTP
            # ----------------------------------------------------

            def send_snapshot(
                self
            ):

                # ------------------------------------------------
                # Не допускаем одновременный запуск нескольких
                # ffmpeg при нескольких нажатиях.
                # ------------------------------------------------

                acquired = parent.snapshot_lock.acquire(
                    timeout=parent.snapshot_timeout + 1
                )

                if not acquired:

                    logger.warning(
                        "Snapshot request rejected: "
                        "another snapshot is running"
                    )

                    self.send_error(
                        503,
                        "Snapshot is busy"
                    )

                    return

                try:

                    data = (
                        parent.create_snapshot()
                    )

                finally:

                    parent.snapshot_lock.release()

                if not data:

                    self.send_error(
                        503,
                        "Cannot get camera snapshot"
                    )

                    return

                try:

                    self.send_response(
                        200
                    )

                    self.send_header(
                        "Content-Type",
                        "image/jpeg"
                    )

                    self.send_header(
                        "Content-Length",
                        str(len(data))
                    )

                    self.send_header(
                        "Cache-Control",
                        "no-cache, no-store, "
                        "must-revalidate"
                    )

                    self.send_header(
                        "Pragma",
                        "no-cache"
                    )

                    self.send_header(
                        "Expires",
                        "0"
                    )

                    self.end_headers()

                    self.wfile.write(
                        data
                    )

                except (
                    BrokenPipeError,
                    ConnectionResetError
                ):

                    logger.debug(
                        "Snapshot client disconnected"
                    )

                except Exception as exc:

                    logger.error(
                        "Error sending snapshot: %s",
                        exc
                    )

            # ----------------------------------------------------
            # INDEX
            # ----------------------------------------------------

            def send_index(
                self
            ):

                videos = []

                try:

                    for filename in os.listdir(
                        video_dir
                    ):

                        if not filename.lower().endswith(
                            ".mp4"
                        ):

                            continue

                        full_path = os.path.join(
                            video_dir,
                            filename
                        )

                        if not os.path.isfile(
                            full_path
                        ):

                            continue

                        try:

                            stat = os.stat(
                                full_path
                            )

                            videos.append({
                                "filename": filename,
                                "size": stat.st_size,
                                "mtime": stat.st_mtime
                            })

                        except OSError:

                            continue

                except OSError as e:

                    logger.error(
                        "Cannot read video directory: %s",
                        e
                    )

                    videos = []

                # Новые сверху
                videos.sort(
                    key=lambda x: x["mtime"],
                    reverse=True
                )

                html = self.render_index(
                    videos
                )

                data = html.encode(
                    "utf-8"
                )

                self.send_response(
                    200
                )

                self.send_header(
                    "Content-Type",
                    "text/html; charset=utf-8"
                )

                self.send_header(
                    "Content-Length",
                    str(len(data))
                )

                self.send_header(
                    "Cache-Control",
                    "no-cache"
                )

                self.end_headers()

                self.wfile.write(
                    data
                )

            # ----------------------------------------------------
            # WATCH PAGE
            # ----------------------------------------------------

            def send_watch_page(
                self,
                filename
            ):

                path = self.safe_path(
                    filename
                )

                if path is None:

                    self.send_error(
                        403
                    )

                    return

                if not os.path.isfile(
                    path
                ):

                    self.send_error(
                        404
                    )

                    return

                filename_encoded = quote(
                    filename,
                    safe=""
                )

                size = os.path.getsize(
                    path
                )

                mtime = os.path.getmtime(
                    path
                )

                date_text = datetime.fromtimestamp(
                    mtime
                ).strftime(
                    "%d.%m.%Y %H:%M:%S"
                )

                html = f"""<!DOCTYPE html>
<html lang="ru">

<head>
<meta charset="UTF-8">
<meta name="viewport"
      content="width=device-width, initial-scale=1.0">

<title>{self.html_escape(filename)}</title>

<link rel="stylesheet" href="/style.css">

</head>

<body>

<div class="container">

    <div class="topbar">

        <a class="back"
           href="/">
            ← Все записи
        </a>

    </div>

    <div class="card">

        <h1>{self.html_escape(filename)}</h1>

        <div class="info">
            {date_text}
            &nbsp; • &nbsp;
            {self.format_size(size)}
        </div>

        <video
            class="video"
            controls
            autoplay
            preload="metadata">

            <source
                src="/video/{filename_encoded}"
                type="video/mp4">

            Ваш браузер не поддерживает
            воспроизведение видео.

        </video>

        <div class="actions">

            <a
                class="button"
                href="/download/{filename_encoded}">
                Скачать
            </a>

        </div>

    </div>

</div>

</body>
</html>
"""

                data = html.encode(
                    "utf-8"
                )

                self.send_response(
                    200
                )

                self.send_header(
                    "Content-Type",
                    "text/html; charset=utf-8"
                )

                self.send_header(
                    "Content-Length",
                    str(len(data))
                )

                self.end_headers()

                self.wfile.write(
                    data
                )

            # ----------------------------------------------------
            # VIDEO
            # ----------------------------------------------------

            def send_video(
                self,
                filename,
                download=False,
                head_only=False
            ):

                path = self.safe_path(
                    filename
                )

                if path is None:

                    self.send_error(
                        403
                    )

                    return

                if not os.path.isfile(
                    path
                ):

                    self.send_error(
                        404
                    )

                    return

                try:

                    file_size = os.path.getsize(
                        path
                    )

                except OSError:

                    self.send_error(
                        404
                    )

                    return

                content_type = (
                    mimetypes.guess_type(
                        path
                    )[0]
                    or "video/mp4"
                )

                # ------------------------------------------------
                # Range
                # ------------------------------------------------

                range_header = self.headers.get(
                    "Range"
                )

                start = 0

                end = file_size - 1

                partial = False

                if range_header:

                    try:

                        if not range_header.startswith(
                            "bytes="
                        ):

                            raise ValueError

                        range_value = (
                            range_header[6:]
                            .split(",")[0]
                            .strip()
                        )

                        if "-" not in range_value:

                            raise ValueError

                        start_text, end_text = (
                            range_value.split(
                                "-",
                                1
                            )
                        )

                        if start_text:

                            start = int(
                                start_text
                            )

                            if end_text:

                                end = int(
                                    end_text
                                )

                            else:

                                end = (
                                    file_size - 1
                                )

                        else:

                            # bytes=-500
                            length = int(
                                end_text
                            )

                            if length <= 0:

                                raise ValueError

                            if length > file_size:

                                length = file_size

                            start = (
                                file_size - length
                            )

                            end = (
                                file_size - 1
                            )

                        if (
                            start < 0
                            or start >= file_size
                            or end < start
                            or end >= file_size
                        ):

                            raise ValueError

                        partial = True

                    except (
                        ValueError,
                        TypeError
                    ):

                        self.send_response(
                            416
                        )

                        self.send_header(
                            "Content-Range",
                            f"bytes */{file_size}"
                        )

                        self.end_headers()

                        return

                content_length = (
                    end - start + 1
                )

                # ------------------------------------------------
                # Headers
                # ------------------------------------------------

                if partial:

                    self.send_response(
                        206
                    )

                    self.send_header(
                        "Content-Range",
                        f"bytes {start}-{end}/{file_size}"
                    )

                else:

                    self.send_response(
                        200
                    )

                self.send_header(
                    "Content-Type",
                    content_type
                )

                self.send_header(
                    "Accept-Ranges",
                    "bytes"
                )

                self.send_header(
                    "Content-Length",
                    str(content_length)
                )

                if download:

                    self.send_header(
                        "Content-Disposition",
                        "attachment; filename=\""
                        + filename.replace(
                            '"',
                            ""
                        )
                        + "\""
                    )

                else:

                    self.send_header(
                        "Content-Disposition",
                        "inline"
                    )

                self.end_headers()

                if head_only:

                    return

                # ------------------------------------------------
                # Send file
                # ------------------------------------------------

                try:

                    with open(
                        path,
                        "rb"
                    ) as f:

                        f.seek(
                            start
                        )

                        remaining = (
                            content_length
                        )

                        buffer_size = (
                            1024 * 1024
                        )

                        while remaining > 0:

                            chunk_size = min(
                                buffer_size,
                                remaining
                            )

                            data = f.read(
                                chunk_size
                            )

                            if not data:

                                break

                            self.wfile.write(
                                data
                            )

                            remaining -= len(
                                data
                            )

                except (
                    BrokenPipeError,
                    ConnectionResetError
                ):

                    # Пользователь остановил просмотр
                    pass

                except Exception as e:

                    logger.error(
                        "Error sending video %s: %s",
                        filename,
                        e
                    )

            # ----------------------------------------------------
            # CSS
            # ----------------------------------------------------

            def send_css(
                self
            ):

                css = r"""
* {
    box-sizing: border-box;
}

html,
body {
    margin: 0;
    padding: 0;

    background: #252525;
    color: #eeeeee;

    font-family:
        Arial,
        Helvetica,
        sans-serif;
}

body {
    min-height: 100vh;
}

.container {
    width: 100%;
    max-width: 1200px;

    margin: 0 auto;

    padding: 20px;
}

.topbar {
    margin-bottom: 20px;
}

.back {
    color: #dddddd;

    text-decoration: none;

    font-size: 18px;
}

.back:hover {
    color: #ffffff;
}

h1 {
    margin: 0 0 8px 0;

    font-size: 24px;
}

.card {
    background: #303030;

    border: 1px solid #444444;

    border-radius: 6px;

    padding: 20px;

    margin-bottom: 15px;
}

.info {
    color: #999999;

    font-size: 14px;

    margin-bottom: 15px;
}

.video {
    display: block;

    width: 100%;
    max-height: 75vh;

    background: #000000;

    border-radius: 4px;
}

.actions {
    margin-top: 15px;
}

.button {
    display: inline-block;

    padding: 10px 18px;

    background: #444444;

    color: #ffffff;

    text-decoration: none;

    border-radius: 4px;

    font-size: 15px;

    border: 0;

    cursor: pointer;
}

.button:hover {
    background: #555555;
}

.snapshot-card {
    margin-bottom: 20px;
}

.snapshot-header {
    display: flex;

    align-items: center;

    justify-content: space-between;

    gap: 15px;

    margin-bottom: 15px;
}

.snapshot-title {
    font-size: 22px;

    font-weight: bold;
}

.snapshot-image-container {
    width: 100%;

    background: #000000;

    border-radius: 4px;

    overflow: hidden;

    text-align: center;
}

.snapshot-image {
    display: block;

    width: 100%;

    height: auto;

    max-height: 70vh;

    object-fit: contain;

    background: #000000;
}

.snapshot-placeholder {
    min-height: 250px;

    display: flex;

    align-items: center;

    justify-content: center;

    color: #777777;

    font-size: 16px;
}

.snapshot-status {
    margin-top: 10px;

    color: #888888;

    font-size: 13px;
}

.video-list {
    display: flex;

    flex-direction: column;

    gap: 8px;
}

.video-row {
    display: flex;

    align-items: center;

    justify-content: space-between;

    gap: 15px;

    padding: 14px 16px;

    background: #303030;

    border: 1px solid #3f3f3f;

    border-radius: 5px;
}

.video-row:hover {
    background: #353535;
}

.video-name {
    flex: 1;

    min-width: 0;
}

.video-name a {
    color: #eeeeee;

    text-decoration: none;

    font-size: 17px;

    word-break: break-all;
}

.video-name a:hover {
    color: #ffffff;
}

.video-info {
    color: #999999;

    font-size: 13px;

    white-space: nowrap;
}

.video-actions {
    display: flex;

    gap: 8px;

    white-space: nowrap;
}

.small-button {
    display: inline-block;

    padding: 7px 11px;

    background: #404040;

    color: #dddddd;

    text-decoration: none;

    border-radius: 3px;

    font-size: 13px;
}

.small-button:hover {
    background: #505050;

    color: #ffffff;
}

.empty {
    padding: 40px;

    text-align: center;

    color: #888888;

    background: #303030;

    border-radius: 5px;

    border: 1px solid #3f3f3f;
}

.header {
    margin-bottom: 20px;
}

.header h1 {
    font-size: 28px;
}

.header-info {
    color: #999999;

    font-size: 14px;
}

@media (max-width: 700px) {

    .container {
        padding: 10px;
    }

    .snapshot-header {
        flex-direction: column;

        align-items: stretch;
    }

    .snapshot-header .button {
        width: 100%;

        text-align: center;
    }

    .video-row {
        flex-direction: column;

        align-items: stretch;
    }

    .video-info {
        white-space: normal;
    }

    .video-actions {
        width: 100%;
    }

    .small-button {
        text-align: center;

        flex: 1;
    }
}
"""

                data = css.encode(
                    "utf-8"
                )

                self.send_response(
                    200
                )

                self.send_header(
                    "Content-Type",
                    "text/css; charset=utf-8"
                )

                self.send_header(
                    "Content-Length",
                    str(len(data))
                )

                self.end_headers()

                self.wfile.write(
                    data
                )

            # ----------------------------------------------------
            # HTML INDEX
            # ----------------------------------------------------

            def render_index(
                self,
                videos
            ):

                total_size = sum(
                    video["size"]
                    for video in videos
                )

                rows = []

                for video in videos:

                    filename = (
                        video["filename"]
                    )

                    encoded = quote(
                        filename,
                        safe=""
                    )

                    date_text = datetime.fromtimestamp(
                        video["mtime"]
                    ).strftime(
                        "%d.%m.%Y %H:%M:%S"
                    )

                    size_text = self.format_size(
                        video["size"]
                    )

                    rows.append(
                        f"""
<div class="video-row">

    <div class="video-name">

        <a href="/watch/{encoded}">
            {self.html_escape(filename)}
        </a>

    </div>

    <div class="video-info">
        {date_text} &nbsp; • &nbsp; {size_text}
    </div>

    <div class="video-actions">

        <a
            class="small-button"
            href="/watch/{encoded}">
            Просмотр
        </a>

        <a
            class="small-button"
            href="/download/{encoded}">
            Скачать
        </a>

    </div>

</div>
"""
                    )

                if rows:

                    content = (
                        '<div class="video-list">'
                        + "\n".join(rows)
                        + "</div>"
                    )

                else:

                    content = """
<div class="empty">
    Записей пока нет
</div>
"""

                # ------------------------------------------------
                # Snapshot block
                # ------------------------------------------------

                if parent.camera_host:

                    snapshot_block = """
<div class="card snapshot-card">

    <div class="snapshot-header">

        <div class="snapshot-title">
            Камера
        </div>

        <button
            class="button"
            type="button"
            onclick="updateSnapshot()"
            id="snapshot-button">
            Обновить кадр
        </button>

    </div>

    <div class="snapshot-image-container">

        <div
            class="snapshot-placeholder"
            id="snapshot-placeholder">
            Нажмите «Обновить кадр»
        </div>

        <img
            id="snapshot-image"
            class="snapshot-image"
            src=""
            alt="Кадр с камеры"
            style="display: none;">

    </div>

    <div
        class="snapshot-status"
        id="snapshot-status">
    </div>

</div>

<script>

function updateSnapshot() {

    const button =
        document.getElementById(
            "snapshot-button"
        );

    const image =
        document.getElementById(
            "snapshot-image"
        );

    const placeholder =
        document.getElementById(
            "snapshot-placeholder"
        );

    const status =
        document.getElementById(
            "snapshot-status"
        );

    button.disabled = true;

    button.textContent =
        "Получение кадра...";

    status.textContent =
        "";

    placeholder.style.display =
        "flex";

    placeholder.textContent =
        "Получение изображения...";

    image.style.display =
        "none";

    const imageUrl =
        "snapshot?t="
        + Date.now();

    const testImage =
        new Image();

    testImage.onload = function() {

        image.src = imageUrl;

        image.style.display =
            "block";

        placeholder.style.display =
            "none";

        button.disabled =
            false;

        button.textContent =
            "Обновить кадр";

        status.textContent =
            "Кадр получен";

    };

    testImage.onerror = function() {

        button.disabled =
            false;

        button.textContent =
            "Обновить кадр";

        placeholder.style.display =
            "flex";

        placeholder.textContent =
            "Не удалось получить кадр";

        status.textContent =
            "Ошибка получения изображения";

    };

    testImage.src =
        imageUrl;
}

</script>
"""

                else:

                    snapshot_block = ""

                html = f"""<!DOCTYPE html>
<html lang="ru">

<head>

<meta charset="UTF-8">

<meta
    name="viewport"
    content="width=device-width, initial-scale=1.0">

<title>Camera Monitor</title>

<link
    rel="stylesheet"
    href="/style.css">

</head>

<body>

<div class="container">

    {snapshot_block}

    <div class="header">

        <div class="header-info">

            Записей: {len(videos)}
            &nbsp; • &nbsp;
            Общий размер: {self.format_size(total_size)}

        </div>

    </div>

    {content}

</div>

</body>

</html>
"""

                return html

            # ----------------------------------------------------
            # HELPERS
            # ----------------------------------------------------

            @staticmethod
            def format_size(
                size
            ):

                if size < 1024:

                    return f"{size} B"

                if size < 1024 * 1024:

                    return (
                        f"{size / 1024:.1f} KB"
                    )

                if size < 1024 * 1024 * 1024:

                    return (
                        f"{size / (1024 * 1024):.1f} MB"
                    )

                return (
                    f"{size / (1024 * 1024 * 1024):.2f} GB"
                )

            @staticmethod
            def html_escape(
                value
            ):

                value = str(
                    value
                )

                return (
                    value
                    .replace(
                        "&",
                        "&amp;"
                    )
                    .replace(
                        "<",
                        "&lt;"
                    )
                    .replace(
                        ">",
                        "&gt;"
                    )
                    .replace(
                        '"',
                        "&quot;"
                    )
                    .replace(
                        "'",
                        "&#39;"
                    )
                )

        try:

            self.server = ThreadingHTTPServer(
                (
                    self.host,
                    self.port
                ),
                Handler
            )

        except Exception as e:

            logger.error(
                "Cannot start video web server: %s",
                e
            )

            raise

        self.thread = threading.Thread(
            target=self._run,
            name="video-web",
            daemon=True
        )

        self.thread.start()

        logger.info(
            "Video web server started: "
            "http://%s:%s/",
            self.host,
            self.port
        )

    # ============================================================
    # SERVER LOOP
    # ============================================================

    def _run(
        self
    ):

        try:

            self.server.serve_forever(
                poll_interval=0.5
            )

        except Exception as e:

            if self.server is not None:

                logger.error(
                    "Video web server error: %s",
                    e
                )

    # ============================================================
    # STOP
    # ============================================================

    def stop(
        self
    ):

        if self.server is None:

            return

        logger.info(
            "Stopping video web server"
        )

        try:

            self.server.shutdown()

        except Exception:

            pass

        try:

            self.server.server_close()

        except Exception:

            pass

        self.server = None

        logger.info(
            "Video web server stopped"
        )

