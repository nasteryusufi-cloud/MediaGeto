"""
MediaGet - Flet (Flutter) mobil + masaüstü medya indirici (tek dosya)
====================================================================
PC'de çalıştırma:
    pip install -r requirements.txt
    python main.py

Android APK (Flet 0.24.1):
    flet build apk --project "MediaGet" --product "MediaGet" --org "com.mediaget"

NOT: Android 10+ cihazlarda genel "Download" klasörüne doğrudan yazma izni
verilmemiş olabilir. Bu durumda uygulama çökmez; otomatik olarak
uygulamanın kalıcı/yazılabilir klasörüne kaydeder ve ekranda gösterir.
"""

import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urlparse

try:  # Android / bazı Python dağıtımlarında SSL sertifika sorununu önler
    import certifi

    ca_bundle = certifi.where()
    if not os.environ.get("SSL_CERT_FILE"):
        os.environ["SSL_CERT_FILE"] = ca_bundle
    if not os.environ.get("REQUESTS_CA_BUNDLE"):
        os.environ["REQUESTS_CA_BUNDLE"] = ca_bundle
except Exception:
    pass

import flet as ft
import yt_dlp
from yt_dlp.utils import DownloadCancelled

# ----------------------------------------------------------------------------
# Renk paleti (Monokrom)
# ----------------------------------------------------------------------------
BG = "#0D0D0D"
CARD = "#171717"
BORDER = "#262626"
FG = "#FFFFFF"
MUTED = "#8A8A8A"

# Flet sürümleri arası uyumluluk
ICONS = getattr(ft, "Icons", None) or getattr(ft, "icons")
IMG_COVER = ft.ImageFit.COVER if hasattr(ft, "ImageFit") else getattr(ft, "BoxFit").COVER
TOP_CENTER = getattr(getattr(ft, "alignment", None), "top_center", None) or getattr(
    getattr(ft, "Alignment", None), "TOP_CENTER", None
)

ANDROID_DOWNLOAD = Path("/storage/emulated/0/Download")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
QUALITY_TIERS = (2160, 1440, 1080, 720, 480, 360)


# ----------------------------------------------------------------------------
# Yardımcı fonksiyonlar
# ----------------------------------------------------------------------------
def get_ffmpeg_path() -> Optional[str]:
    """Uygulama klasöründe çalıştırılabilir ffmpeg varsa yolunu döndürür, yoksa None."""
    try:
        here = Path(__file__).resolve().parent
    except Exception:
        return None
    for name in ("ffmpeg.exe", "ffmpeg"):
        candidate = here / name
        if candidate.is_file():
            if os.name == "nt" or os.access(candidate, os.X_OK):
                return str(candidate)
    return None


def ffmpeg_available() -> bool:
    return bool(get_ffmpeg_path() or shutil.which("ffmpeg"))


def is_writable(path: Path) -> bool:
    """Klasörün gerçekten yazılabilir olup olmadığını dener."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".mediaget_write_test_{os.getpid()}_{threading.get_ident()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False


def get_download_dir() -> tuple[Path, str]:
    """
    (klasör, not) döndürür.
    Android -> /storage/emulated/0/Download, PC -> ~/Downloads.
    Yazma izni yoksa uygulamanın yazılabilir klasörüne düşer.
    """
    is_android = (
        os.getenv("FLET_PLATFORM") == "android"
        or ANDROID_DOWNLOAD.exists()
        or Path("/storage/emulated/0").exists()
    )
    primary = ANDROID_DOWNLOAD if is_android else (Path.home() / "Downloads")
    if is_writable(primary):
        return primary, ""

    candidates = []
    app_data = os.getenv("FLET_APP_STORAGE_DATA")
    if app_data:
        candidates.append(Path(app_data) / "MediaGet")
    try:
        candidates.append(Path.cwd() / "MediaGet")
    except Exception:
        pass
    try:
        candidates.append(Path(tempfile.gettempdir()) / "MediaGet")
    except Exception:
        pass

    note = "İzin verilmediği için uygulamanın özel klasörü kullanılıyor."
    for candidate in candidates:
        if is_writable(candidate):
            return candidate, note

    return Path.cwd(), note


def clean(text) -> str:
    return ANSI_RE.sub("", str(text)).replace("\r", "").strip()


def truncate_text(text: str, max_len: int = 1200) -> str:
    text = clean(text)
    if len(text) <= max_len:
        return text
    return text[: max_len - 3].rstrip() + "..."


def fmt_duration(sec) -> str:
    if sec is None or isinstance(sec, bool):
        return "--:--"
    try:
        total = int(float(sec))
    except (TypeError, ValueError, OverflowError):
        return "--:--"
    if total < 0:
        return "--:--"
    if total == 0:
        return "00:00"
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def fmt_size(num_bytes) -> str:
    if not num_bytes or num_bytes < 0:
        return ""
    val = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024
    return ""


def normalize_url(raw: str) -> Optional[str]:
    """
    Kullanıcı girdisinden geçerli bir http/https bağlantısı çıkarır ve doğrular.
    Mobil paylaşım metinlerini ("Video başlığı https://youtu.be/...") destekler.
    """
    text = (raw or "").strip()
    if not text:
        return None

    match = URL_IN_TEXT_RE.search(text)
    if match:
        candidate = match.group(0).rstrip(".,;)>\"]'")
    else:
        if any(ch.isspace() for ch in text):
            return None
        if "://" in text:
            candidate = text
        elif "." in text:
            candidate = f"https://{text}"
        else:
            return None

    try:
        parsed = urlparse(candidate)
    except Exception:
        return None

    if parsed.scheme.lower() not in ("http", "https"):
        return None
    host = parsed.hostname or ""
    if not host:
        return None
    if host != "localhost" and "." not in host and ":" not in host:
        return None
    return candidate


def pick_thumbnail(info: dict) -> Optional[str]:
    url = info.get("thumbnail")
    if url:
        return url
    thumbs = info.get("thumbnails") or []
    for t in reversed(thumbs):
        if isinstance(t, dict) and t.get("url"):
            return t["url"]
    return None


def available_qualities(info: dict, use_ffmpeg: bool) -> list[int]:
    """Video formatlarından desteklenen kalite basamaklarını döndürür."""
    formats = info.get("formats") or []
    progressive_heights = []
    all_video_heights = []

    for fmt in formats:
        if not isinstance(fmt, dict):
            continue
        h = fmt.get("height")
        vcodec = fmt.get("vcodec")
        acodec = fmt.get("acodec")
        if not h or not isinstance(h, (int, float)) or vcodec == "none":
            continue
        h_int = int(h)
        all_video_heights.append(h_int)
        if acodec and acodec != "none":
            progressive_heights.append(h_int)

    usable = all_video_heights if use_ffmpeg else (progressive_heights or all_video_heights)
    if not usable:
        return [1080, 720, 480, 360]

    max_h = max(usable)
    result = []
    for tier in QUALITY_TIERS:
        if tier in (2160, 1440):
            if max_h >= tier:
                result.append(tier)
        elif tier <= max_h:
            result.append(tier)

    if not result:
        # Tüm video akışları 360p altındaysa veya ara çözünürlük ise uygun tek üst sınır ekle
        above = [t for t in (1080, 720, 480, 360) if t >= max_h]
        result.append(min(above) if above else 360)
    elif max_h < 1080 and max_h not in result:
        above = [t for t in (1080, 720, 480, 360) if t >= max_h]
        if above:
            cap = min(above)
            if cap not in result:
                result.insert(0, cap)

    return sorted(set(result), reverse=True)


def resolve_entry_info(ydl, info: dict, original_url: str) -> tuple[dict, str]:
    """Oynatma listesi gelirse yalnızca ilk videoyu tembel şekilde çözümler."""
    entries = info.get("entries")
    if not entries:
        target_url = info.get("webpage_url") or info.get("original_url") or original_url
        return info, target_url

    first = next((e for e in entries if e), None)
    if not first:
        raise RuntimeError("Listede video bulunamadı.")

    entry_url = first.get("webpage_url") or first.get("url")
    if (first.get("_type") in ("url", "url_transparent") or not first.get("formats")) and entry_url:
        detailed = ydl.extract_info(entry_url, download=False)
        if detailed:
            first = detailed
            entry_url = first.get("webpage_url") or first.get("original_url") or entry_url

    return first, entry_url or original_url


def cleanup_partial_files(paths: Iterable[str]) -> None:
    """İptal edilen indirmelerden kalan geçici .part / .ytdl dosyalarını temizler."""
    for raw in paths:
        if not raw:
            continue
        p = Path(raw)
        candidates = [p] if p.name.endswith((".part", ".ytdl")) else []
        candidates.extend([Path(f"{raw}.part"), Path(f"{raw}.ytdl")])
        for c in candidates:
            try:
                if c.is_file() and c.name.endswith((".part", ".ytdl")):
                    c.unlink()
            except Exception:
                pass


class YtDlpLogger:
    """yt-dlp çıktılarını sustururken hata ve uyarı mesajlarını saklar."""

    def __init__(self):
        self.warnings: list[str] = []
        self.errors: list[str] = []

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        txt = clean(msg)
        if txt:
            self.warnings.append(txt)

    def error(self, msg):
        txt = clean(msg)
        if txt:
            self.errors.append(txt)

    def last_error(self) -> str:
        if self.errors:
            return self.errors[-1]
        if self.warnings:
            return self.warnings[-1]
        return ""


def build_ydl_opts(
    download_dir: Path,
    mode: str,
    quality: int,
    audio_format: str = "mp3_192",
    use_ffmpeg: Optional[bool] = None,
    ffmpeg_path: Optional[str] = None,
    progress_hooks=None,
    postprocessor_hooks=None,
    logger=None,
) -> dict:
    """yt-dlp için platforma ve seçilen moda uygun ayar sözlüğünü oluşturur."""
    if use_ffmpeg is None:
        use_ffmpeg = ffmpeg_available()
    if ffmpeg_path is None:
        ffmpeg_path = get_ffmpeg_path()

    opts = {
        "paths": {"home": str(download_dir), "temp": str(download_dir)},
        "outtmpl": "%(title).150B [%(id)s].%(ext)s",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "socket_timeout": 20,
        "retries": 5,
        "fragment_retries": 5,
        "cachedir": False,  # Android'de salt-okunur ev dizini hatasını önler
        "updatetime": False,
        "windowsfilenames": True,  # Android/FAT/Windows için sorunlu karakterleri temizler
    }
    if progress_hooks is not None:
        opts["progress_hooks"] = progress_hooks
    if postprocessor_hooks is not None:
        opts["postprocessor_hooks"] = postprocessor_hooks
    if logger is not None:
        opts["logger"] = logger
    if ffmpeg_path:
        opts["ffmpeg_location"] = ffmpeg_path

    if mode == "video":
        if use_ffmpeg:
            opts["format"] = (
                f"bestvideo[height<={quality}][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
                f"bestvideo[height<={quality}][ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={quality}]+bestaudio/"
                f"best[height<={quality}]/best"
            )
            opts["merge_output_format"] = "mp4"
        else:
            # Birleştirme gerektirmeyen tek parça akış
            opts["format"] = (
                f"best[height<={quality}][ext=mp4]/"
                f"best[height<={quality}]/"
                f"best[ext=mp4]/best"
            )
    else:
        if use_ffmpeg and audio_format in ("mp3_192", "mp3_320"):
            kbps = "320" if audio_format == "mp3_320" else "192"
            opts["format"] = "bestaudio/best"
            opts["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": kbps,
                }
            ]
        else:
            # FFmpeg yok veya M4A seçili: doğrudan m4a / orijinal ses
            opts["format"] = "bestaudio[ext=m4a]/bestaudio/best"
    return opts


# ----------------------------------------------------------------------------
# Ana uygulama
# ----------------------------------------------------------------------------
def main(page: ft.Page):
    page.title = "MediaGet"
    page.bgcolor = BG
    page.padding = 0
    page.theme_mode = ft.ThemeMode.DARK

    # Masaüstünde telefon gibi görünsün (eski/yeni Flet uyumlu)
    try:
        page.window.width = 400
        page.window.height = 800
        page.window.min_width = 340
        page.window.min_height = 560
    except Exception:
        try:
            page.window_width = 400
            page.window_height = 800
        except Exception:
            pass

    initial_dir, dir_note = get_download_dir()
    has_ffmpeg = ffmpeg_available()

    state = {
        "info": None,
        "input_url": "",  # kullanıcının analiz ettiği girdi URL'si
        "url": "",  # indirmede kullanılacak çözümlenmiş tekil URL
        "mode": "video",  # video | audio
        "quality": 1080,
        "qualities": [1080, 720, 480, 360],
        "audio_format": "mp3_192" if has_ffmpeg else "m4a",
        "busy": False,
        "phase": "idle",  # idle | analyzing | downloading
        "job_id": 0,
        "cancel_requested": False,
        "part": 1,
        "last_ui": 0.0,
        "download_dir": initial_dir,
        "dir_note": dir_note,
    }

    def safe_update():
        try:
            page.update()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Bildirimler (SnackBar / AlertDialog) - tüm Flet sürümleri
    # ------------------------------------------------------------------
    snack_text = ft.Text("", color=BG)
    snack_ctrl = ft.SnackBar(content=snack_text, bgcolor=FG, duration=3000)

    alert_title = ft.Text("", color=FG, weight=ft.FontWeight.BOLD)
    alert_body = ft.Text("", color=MUTED, selectable=True)
    alert_dlg = ft.AlertDialog(
        modal=True,
        scrollable=True,
        bgcolor=CARD,
        title=alert_title,
        content=alert_body,
    )

    def open_overlay(ctrl, kind):
        try:
            if hasattr(page, "open"):  # Flet 0.23 - 0.28 (0.24.1 dahil)
                page.open(ctrl)
            elif hasattr(page, "show_dialog"):  # Flet >= 0.80
                page.show_dialog(ctrl)
            else:  # Flet 0.21 - 0.22
                if kind == "snack":
                    page.snack_bar = ctrl
                else:
                    page.dialog = ctrl
                ctrl.open = True
                page.update()
        except Exception:
            pass

    def close_dialog(dlg):
        try:
            if hasattr(page, "pop_dialog"):
                page.pop_dialog()
            elif hasattr(page, "close"):
                page.close(dlg)
            else:
                dlg.open = False
                page.update()
        except Exception:
            dlg.open = False
            safe_update()

    alert_dlg.actions = [
        ft.TextButton("Tamam", on_click=lambda e: close_dialog(alert_dlg))
    ]

    def snack(message: str):
        snack_text.value = message
        open_overlay(snack_ctrl, "snack")

    def alert(title: str, message: str):
        alert_title.value = title
        alert_body.value = truncate_text(message)
        open_overlay(alert_dlg, "dialog")

    # ------------------------------------------------------------------
    # Buton / chip yardımcıları (ElevatedButton API değişikliklerinden bağımsız)
    # ------------------------------------------------------------------
    def make_button(label, icon, height=50, primary=True):
        fg = BG if primary else FG
        bg = FG if primary else CARD
        txt = ft.Text(label, color=fg, size=15, weight=ft.FontWeight.BOLD)
        box = ft.Container(
            content=ft.Row(
                [ft.Icon(icon, color=fg, size=20), txt],
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=8,
            ),
            bgcolor=bg,
            border=None if primary else ft.border.all(1, BORDER),
            border_radius=12,
            height=height,
            ink=True,
        )
        return box, txt

    def set_enabled(box, enabled: bool):
        box.opacity = 1 if enabled else 0.45
        box.disabled = not enabled

    def chip(label, selected, on_click, icon=None):
        color = BG if selected else FG
        row = [ft.Text(label, color=color, size=13, weight=ft.FontWeight.W_600)]
        if icon:
            row.insert(0, ft.Icon(icon, color=color, size=18))
        return ft.Container(
            content=ft.Row(row, spacing=6, tight=True),
            bgcolor=FG if selected else CARD,
            border=ft.border.all(1, FG if selected else BORDER),
            border_radius=10,
            padding=ft.padding.symmetric(horizontal=14, vertical=10),
            on_click=on_click,
            ink=True,
        )

    # ------------------------------------------------------------------
    # Bileşenler
    # ------------------------------------------------------------------
    def clear_stale_preview():
        state["info"] = None
        state["input_url"] = ""
        state["url"] = ""
        preview_card.visible = False
        options_card.visible = False
        download_btn.visible = False
        progress_card.visible = False

    def on_url_change(_=None):
        raw = (url_field.value or "").strip()
        clear_btn.visible = bool(raw)
        if state["info"] is not None:
            normalized = normalize_url(raw) or raw
            if normalized != state["input_url"]:
                clear_stale_preview()
        safe_update()

    url_field = ft.TextField(
        hint_text="Video bağlantısını yapıştır...",
        hint_style=ft.TextStyle(color=MUTED),
        color=FG,
        bgcolor=CARD,
        border_color=BORDER,
        focused_border_color=FG,
        border_radius=12,
        cursor_color=FG,
        prefix_icon=ICONS.LINK,
        on_change=on_url_change,
        expand=True,
    )

    def on_paste(_=None):
        if state["busy"]:
            return
        try:
            clip = page.get_clipboard()
        except Exception:
            snack("Pano okunamadı; bağlantıyı manuel yapıştırabilirsin.")
            return
        clip_text = (clip or "").strip()
        if not clip_text:
            snack("Pano boş.")
            return
        clean_url = normalize_url(clip_text) or clip_text
        url_field.value = clean_url
        clear_btn.visible = True
        if state["info"] is not None and clean_url != state["input_url"]:
            clear_stale_preview()
        safe_update()

    def on_clear(_=None):
        if state["busy"]:
            return
        url_field.value = ""
        clear_btn.visible = False
        clear_stale_preview()
        safe_update()

    paste_btn = ft.Container(
        content=ft.Icon(ICONS.CONTENT_PASTE, color=FG, size=20),
        bgcolor=CARD,
        border=ft.border.all(1, BORDER),
        border_radius=12,
        width=48,
        height=48,
        tooltip="Panodan yapıştır",
        on_click=on_paste,
        ink=True,
    )
    clear_btn = ft.Container(
        content=ft.Icon(ICONS.CLOSE, color=MUTED, size=20),
        bgcolor=CARD,
        border=ft.border.all(1, BORDER),
        border_radius=12,
        width=48,
        height=48,
        tooltip="Temizle",
        on_click=on_clear,
        visible=False,
        ink=True,
    )

    analyze_btn, analyze_lbl = make_button("Analiz Et", ICONS.SEARCH)
    download_btn, download_lbl = make_button("İndir", ICONS.DOWNLOAD, height=54)
    download_btn.visible = False
    cancel_btn, cancel_lbl = make_button(
        "İptal Et", ICONS.STOP_ROUNDED, height=46, primary=False
    )
    cancel_btn.visible = False

    # Önizleme kartı (kapak: ft.Image, PIL/requests yok)
    thumb_box = ft.Container(
        height=190,
        border_radius=12,
        bgcolor=BORDER,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
    )
    title_text = ft.Text(
        "",
        color=FG,
        size=16,
        weight=ft.FontWeight.BOLD,
        max_lines=3,
        overflow=ft.TextOverflow.ELLIPSIS,
    )
    meta_text = ft.Text("", color=MUTED, size=12)
    preview_card = ft.Container(
        visible=False,
        bgcolor=CARD,
        border=ft.border.all(1, BORDER),
        border_radius=16,
        padding=12,
        content=ft.Column([thumb_box, title_text, meta_text], spacing=8),
    )

    # Seçenekler
    options_col = ft.Column(spacing=10)

    def set_mode(mode):
        if state["busy"]:
            return
        state["mode"] = mode
        render_options()
        safe_update()

    def set_quality(q):
        if state["busy"]:
            return
        state["quality"] = q
        render_options()
        safe_update()

    def set_audio_format(fmt_code):
        if state["busy"]:
            return
        state["audio_format"] = fmt_code
        render_options()
        safe_update()

    def quality_label(q: int) -> str:
        return "2160p (4K)" if q >= 2160 else f"{q}p"

    def render_options():
        audio_chip_label = "Sadece Ses (MP3/M4A)" if has_ffmpeg else "Sadece Ses (M4A)"
        controls = [
            ft.Text("Format", color=MUTED, size=12),
            ft.Row(
                [
                    chip(
                        "Video (MP4)",
                        state["mode"] == "video",
                        lambda e: set_mode("video"),
                        ICONS.VIDEOCAM,
                    ),
                    chip(
                        audio_chip_label,
                        state["mode"] == "audio",
                        lambda e: set_mode("audio"),
                        ICONS.MUSIC_NOTE,
                    ),
                ],
                spacing=8,
                wrap=True,
            ),
        ]
        if state["mode"] == "video":
            controls.append(ft.Text("Maksimum kalite", color=MUTED, size=12))
            controls.append(
                ft.Row(
                    [
                        chip(
                            quality_label(q),
                            state["quality"] == q,
                            lambda e, q=q: set_quality(q),
                        )
                        for q in state["qualities"]
                    ],
                    spacing=8,
                    wrap=True,
                )
            )
        elif has_ffmpeg:
            controls.append(ft.Text("Ses formatı", color=MUTED, size=12))
            controls.append(
                ft.Row(
                    [
                        chip(
                            label,
                            state["audio_format"] == code,
                            lambda e, code=code: set_audio_format(code),
                        )
                        for code, label in (
                            ("mp3_192", "MP3 192k"),
                            ("mp3_320", "MP3 320k"),
                            ("m4a", "M4A (Orijinal)"),
                        )
                    ],
                    spacing=8,
                    wrap=True,
                )
            )
        options_col.controls = controls

    render_options()

    options_card = ft.Container(
        visible=False,
        bgcolor=CARD,
        border=ft.border.all(1, BORDER),
        border_radius=16,
        padding=14,
        content=options_col,
    )

    # İlerleme
    progress_bar = ft.ProgressBar(
        value=0, color=FG, bgcolor=BORDER, bar_height=8, border_radius=4
    )
    percent_text = ft.Text("0%", color=FG, size=14, weight=ft.FontWeight.BOLD)
    speed_text = ft.Text("0.00 MB/s", color=MUTED, size=12)
    eta_text = ft.Text("Kalan: --:--", color=MUTED, size=12)
    status_text = ft.Text("", color=MUTED, size=12)
    progress_card = ft.Container(
        visible=False,
        bgcolor=CARD,
        border=ft.border.all(1, BORDER),
        border_radius=16,
        padding=14,
        content=ft.Column(
            [
                ft.Row(
                    [status_text, percent_text],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                progress_bar,
                ft.Row(
                    [speed_text, eta_text],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
            ],
            spacing=10,
        ),
    )

    # Kayıt yeri bilgi etiketi + klasör seçici
    dir_path_text = ft.Text(str(state["download_dir"]), color=FG, size=12, selectable=True)
    dir_note_text = ft.Text(
        state["dir_note"],
        color=MUTED,
        size=10,
        italic=True,
        visible=bool(state["dir_note"]),
    )

    def on_dir_picked(e):
        picked = getattr(e, "path", None)
        if not picked:
            return
        candidate = Path(picked)
        if not is_writable(candidate):
            snack("Seçilen klasöre yazma izni yok.")
            return
        state["download_dir"] = candidate
        state["dir_note"] = ""
        dir_path_text.value = str(candidate)
        dir_note_text.value = ""
        dir_note_text.visible = False
        safe_update()
        snack("Kayıt klasörü güncellendi.")

    dir_picker = ft.FilePicker(on_result=on_dir_picked)
    page.overlay.append(dir_picker)

    def on_pick_dir(_=None):
        if state["busy"]:
            return
        try:
            dir_picker.get_directory_path(
                dialog_title="İndirme klasörü seç",
                initial_directory=str(state["download_dir"]),
            )
        except Exception:
            snack("Bu cihazda klasör seçici kullanılamıyor.")

    def on_copy_dir(_=None):
        try:
            page.set_clipboard(str(state["download_dir"]))
            snack("Klasör yolu kopyalandı.")
        except Exception:
            snack("Klasör yolu kopyalanamadı.")

    pick_dir_btn = ft.IconButton(
        icon=ICONS.CREATE_NEW_FOLDER,
        icon_color=FG,
        icon_size=18,
        tooltip="Klasör değiştir",
        on_click=on_pick_dir,
    )
    copy_dir_btn = ft.IconButton(
        icon=ICONS.CONTENT_COPY,
        icon_color=MUTED,
        icon_size=18,
        tooltip="Yolu kopyala",
        on_click=on_copy_dir,
    )

    location_badge = ft.Container(
        bgcolor=CARD,
        border=ft.border.all(1, BORDER),
        border_radius=12,
        padding=ft.padding.symmetric(horizontal=12, vertical=10),
        content=ft.Row(
            [
                ft.Icon(ICONS.FOLDER_OPEN, color=FG, size=18),
                ft.Column(
                    [
                        ft.Text("Kayıt yeri", color=MUTED, size=11),
                        dir_path_text,
                        dir_note_text,
                    ],
                    spacing=2,
                    expand=True,
                ),
                ft.Row([pick_dir_btn, copy_dir_btn], spacing=0, tight=True),
            ],
            spacing=8,
        ),
    )

    ffmpeg_badge = ft.Text(
        "FFmpeg bulundu • Yüksek kalite birleştirme ve MP3 dönüşümü aktif"
        if has_ffmpeg
        else "FFmpeg yok • Tek parça MP4 / M4A modu (Android uyumlu)",
        color=MUTED,
        size=11,
    )

    # ------------------------------------------------------------------
    # Durum yönetimi
    # ------------------------------------------------------------------
    def set_busy(busy: bool, phase: str = "idle"):
        state["busy"] = busy
        state["phase"] = phase if busy else "idle"
        url_field.disabled = busy
        set_enabled(paste_btn, not busy)
        set_enabled(clear_btn, not busy)
        set_enabled(analyze_btn, not busy)
        set_enabled(download_btn, not busy)
        options_card.disabled = busy
        options_card.opacity = 0.65 if busy else 1
        pick_dir_btn.disabled = busy
        cancel_btn.visible = busy
        if busy:
            cancel_lbl.value = "İptal Et"
            set_enabled(cancel_btn, True)

    def on_cancel(_=None):
        if not state["busy"]:
            return
        if state["phase"] == "analyzing":
            state["job_id"] += 1
            analyze_lbl.value = "Analiz Et"
            set_busy(False)
            safe_update()
            snack("Analiz iptal edildi.")
        elif state["phase"] == "downloading":
            state["cancel_requested"] = True
            cancel_lbl.value = "İptal ediliyor..."
            set_enabled(cancel_btn, False)
            status_text.value = "İptal ediliyor..."
            safe_update()

    cancel_btn.on_click = on_cancel

    # ------------------------------------------------------------------
    # Analiz
    # ------------------------------------------------------------------
    def analyze_worker(url: str, job_id: int):
        ydl_logger = YtDlpLogger()
        try:
            opts = {
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "skip_download": True,
                "socket_timeout": 20,
                "cachedir": False,  # Android'de salt-okunur ev dizini hatasını önler
                "logger": ydl_logger,
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                if not info:
                    raise RuntimeError(ydl_logger.last_error() or "Video bilgisi alınamadı.")
                info, resolved_url = resolve_entry_info(ydl, info, url)

            if state["job_id"] != job_id:
                return

            state["info"] = info
            state["input_url"] = url
            state["url"] = resolved_url
            qualities = available_qualities(info, has_ffmpeg)
            state["qualities"] = qualities
            if state["quality"] not in qualities:
                state["quality"] = qualities[0]

            thumb_url = pick_thumbnail(info)
            if thumb_url:
                thumb_box.content = ft.Row(
                    [
                        ft.Image(
                            src=thumb_url,
                            height=190,
                            border_radius=12,
                            fit=IMG_COVER,
                            expand=True,
                            error_content=ft.Container(
                                height=190,
                                alignment=ft.alignment.center,
                                content=ft.Icon(
                                    ICONS.IMAGE_NOT_SUPPORTED, color=MUTED, size=36
                                ),
                            ),
                        )
                    ],
                    spacing=0,
                )
                thumb_box.visible = True
            else:
                thumb_box.content = None
                thumb_box.visible = False

            uploader = (
                info.get("uploader")
                or info.get("channel")
                or info.get("creator")
                or info.get("extractor_key")
                or "Bilinmiyor"
            )
            if info.get("is_live"):
                meta_extra = "Canlı Yayın"
            else:
                meta_extra = fmt_duration(info.get("duration"))
                if qualities:
                    meta_extra = f"{meta_extra}  •  Maks {quality_label(qualities[0])}"

            title_text.value = info.get("title") or "Başlıksız"
            meta_text.value = f"{uploader}  •  {meta_extra}"
            render_options()
            preview_card.visible = True
            options_card.visible = True
            download_btn.visible = True
            progress_card.visible = False
            analyze_lbl.value = "Analiz Et"
            set_busy(False)
            safe_update()
            snack("Analiz tamamlandı.")
        except Exception as ex:  # noqa: BLE001
            if state["job_id"] != job_id:
                return
            analyze_lbl.value = "Analiz Et"
            set_busy(False)
            safe_update()
            err = clean(ex) or ydl_logger.last_error() or "Bilinmeyen analiz hatası."
            alert("Analiz hatası", err)

    def on_analyze(_=None):
        if state["busy"]:
            return
        raw = (url_field.value or "").strip()
        if not raw:
            snack("Lütfen bir bağlantı gir.")
            return
        url = normalize_url(raw)
        if not url:
            snack("Geçerli bir bağlantı gir (http/https).")
            return
        if url != raw:
            url_field.value = url
        clear_btn.visible = True

        state["job_id"] += 1
        my_job_id = state["job_id"]
        clear_stale_preview()
        set_busy(True, phase="analyzing")
        analyze_lbl.value = "Analiz ediliyor..."
        safe_update()
        threading.Thread(
            target=analyze_worker, args=(url, my_job_id), daemon=True
        ).start()

    analyze_btn.on_click = on_analyze
    url_field.on_submit = on_analyze

    # ------------------------------------------------------------------
    # İndirme
    # ------------------------------------------------------------------
    def download_worker(url: str, target_dir: Path, mode: str, quality: int, audio_format: str):
        ydl_logger = YtDlpLogger()
        saved_paths: list[str] = []
        partial_paths: set[str] = set()

        def progress_hook(d):
            for key in ("tmpfilename", "filename"):
                val = d.get(key)
                if val:
                    partial_paths.add(val)

            if state["cancel_requested"]:
                raise DownloadCancelled("İndirme iptal edildi.")

            status = d.get("status")
            if status == "downloading":
                now = time.monotonic()
                if now - state["last_ui"] < 0.2:  # arayüzü boğma (5 FPS yeter)
                    return
                state["last_ui"] = now

                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                done = d.get("downloaded_bytes") or 0
                speed = d.get("speed") or 0
                eta = d.get("eta")

                if total > 0:
                    frac = min(max(done / total, 0.0), 1.0)
                    progress_bar.value = frac
                    percent_text.value = f"{frac * 100:.1f}%"
                elif d.get("fragment_count"):  # HLS / DASH parçalı akışlar
                    frac = min(
                        max((d.get("fragment_index") or 0) / d["fragment_count"], 0.0),
                        1.0,
                    )
                    progress_bar.value = frac
                    percent_text.value = f"{frac * 100:.1f}%"
                else:
                    progress_bar.value = None
                    percent_text.value = fmt_size(done) or "İndiriliyor"

                speed_text.value = f"{speed / 1024 / 1024:.2f} MB/s" if speed else "— MB/s"
                eta_text.value = f"Kalan: {fmt_duration(eta)}"
                part = f" (parça {state['part']})" if state["part"] > 1 else ""
                status_text.value = f"İndiriliyor...{part}"
                safe_update()
            elif status == "finished":
                fn = d.get("filename") or (d.get("info_dict") or {}).get("_filename")
                if fn:
                    saved_paths.append(fn)
                state["part"] += 1
                state["last_ui"] = 0.0
                progress_bar.value = 1
                percent_text.value = "100%"
                eta_text.value = "Kalan: 00:00"
                status_text.value = "Dosya alındı..."
                safe_update()
            elif status == "error":
                status_text.value = "İndirme hatası..."
                safe_update()

        def postprocessor_hook(d):
            if state["cancel_requested"]:
                raise DownloadCancelled("İndirme iptal edildi.")
            st = d.get("status")
            if st == "started":
                progress_bar.value = None  # belirsiz (animasyonlu) çubuk
                status_text.value = "Birleştiriliyor / dönüştürülüyor..."
                safe_update()
            elif st == "finished":
                fp = (d.get("info_dict") or {}).get("filepath")
                if fp:
                    saved_paths.append(fp)

        try:
            if not is_writable(target_dir):
                raise RuntimeError(f"Hedef klasöre yazılamıyor: {target_dir}")

            opts = build_ydl_opts(
                download_dir=target_dir,
                mode=mode,
                quality=quality,
                audio_format=audio_format,
                progress_hooks=[progress_hook],
                postprocessor_hooks=[postprocessor_hook],
                logger=ydl_logger,
            )

            with yt_dlp.YoutubeDL(opts) as ydl:
                ret = ydl.download([url])
                if ret not in (0, None):
                    raise RuntimeError(
                        ydl_logger.last_error() or f"İndirme başarısız (kod: {ret})."
                    )
                if not saved_paths and state["info"]:
                    try:
                        guessed = ydl.prepare_filename(state["info"])
                        if guessed:
                            saved_paths.append(guessed)
                    except Exception:
                        pass

            progress_bar.value = 1
            percent_text.value = "100%"
            status_text.value = "Tamamlandı ✓"
            speed_text.value = "—"
            eta_text.value = "Kalan: 00:00"
            download_lbl.value = "İndir"
            set_busy(False)
            safe_update()

            final_name = Path(saved_paths[-1]).name if saved_paths else ""
            detail = (
                f"Dosya: {final_name}\n\nKlasör:\n{target_dir}"
                if final_name
                else f"Dosya şuraya kaydedildi:\n{target_dir}"
            )
            alert("İndirme tamamlandı", detail)
        except DownloadCancelled:
            cleanup_partial_files(partial_paths)
            progress_bar.value = 0
            percent_text.value = "—"
            speed_text.value = "—"
            eta_text.value = "Kalan: --:--"
            status_text.value = "İptal edildi"
            download_lbl.value = "İndir"
            set_busy(False)
            safe_update()
            snack("İndirme iptal edildi.")
        except Exception as ex:  # noqa: BLE001
            progress_bar.value = 0
            status_text.value = "Hata oluştu"
            download_lbl.value = "İndir"
            set_busy(False)
            safe_update()
            err = clean(ex) or ydl_logger.last_error() or "Bilinmeyen indirme hatası."
            alert("İndirme hatası", err)

    def on_download(_=None):
        if state["busy"] or not state["info"] or not state["url"]:
            return
        set_busy(True, phase="downloading")
        state["cancel_requested"] = False
        state["part"] = 1
        state["last_ui"] = 0.0
        download_lbl.value = "İndiriliyor..."
        progress_bar.value = 0
        percent_text.value = "0%"
        speed_text.value = "0.00 MB/s"
        eta_text.value = "Kalan: --:--"
        status_text.value = "Başlatılıyor..."
        progress_card.visible = True
        safe_update()
        threading.Thread(
            target=download_worker,
            args=(
                state["url"],
                state["download_dir"],
                state["mode"],
                state["quality"],
                state["audio_format"],
            ),
            daemon=True,
        ).start()

    download_btn.on_click = on_download

    # ------------------------------------------------------------------
    # Yerleşim: SafeArea + kaydırılabilir dikey Column
    # ------------------------------------------------------------------
    header = ft.Row(
        [
            ft.Container(
                content=ft.Icon(ICONS.DOWNLOAD_ROUNDED, color=BG, size=22),
                bgcolor=FG,
                border_radius=10,
                padding=8,
            ),
            ft.Column(
                [
                    ft.Text("MediaGet", color=FG, size=22, weight=ft.FontWeight.BOLD),
                    ft.Text("Video ve ses indirici", color=MUTED, size=12),
                ],
                spacing=0,
            ),
        ],
        spacing=12,
    )

    body = ft.Column(
        [
            header,
            ft.Row([url_field, paste_btn, clear_btn], spacing=8),
            analyze_btn,
            preview_card,
            options_card,
            download_btn,
            cancel_btn,
            progress_card,
            location_badge,
            ffmpeg_badge,
        ],
        spacing=14,
        scroll=ft.ScrollMode.AUTO,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )

    container_kwargs = {
        "content": body,
        "padding": ft.padding.all(16),
        "bgcolor": BG,
    }
    if TOP_CENTER is not None:
        container_kwargs["alignment"] = TOP_CENTER

    page.add(
        ft.SafeArea(
            expand=True,
            content=ft.Container(**container_kwargs),
        )
    )


if __name__ == "__main__":
    ft.app(target=main)
