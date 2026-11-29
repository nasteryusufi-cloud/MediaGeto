"""
MediaGet - Flet (Flutter) mobil + masaüstü sürümü  (tek dosya)
===============================================================
PC'de çalıştırma:
    pip install "flet>=0.21.0" yt-dlp certifi
    python mobile_main.py

Android APK:
    flet build apk

pyproject.toml (APK için önerilen ayarlar):
    [project]
    name = "mediaget"
    version = "1.0.0"
    dependencies = ["flet", "yt-dlp", "certifi"]

    [tool.flet.android.permission]
    "android.permission.INTERNET" = true
    "android.permission.WRITE_EXTERNAL_STORAGE" = true
    "android.permission.READ_EXTERNAL_STORAGE" = true

NOT: Android 10+ cihazlarda "Download" klasörüne doğrudan yazma izni
verilmemiş olabilir. Bu durumda uygulama çökmez; otomatik olarak
uygulamanın kendi depolama klasörüne kaydeder ve ekranda gösterir.
"""

import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

try:  # Android / bazı Python dağıtımlarında SSL sertifika sorununu önler
    import certifi

    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
except Exception:
    pass

import flet as ft
import yt_dlp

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

ANDROID_DOWNLOAD = Path("/storage/emulated/0/Download")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


# ----------------------------------------------------------------------------
# Yardımcı fonksiyonlar
# ----------------------------------------------------------------------------
def get_ffmpeg_path():
    """Uygulama klasöründe ffmpeg varsa yolunu döndürür, yoksa None."""
    try:
        here = Path(__file__).resolve().parent
    except Exception:
        return None
    for name in ("ffmpeg.exe", "ffmpeg"):
        candidate = here / name
        if candidate.is_file():
            return str(candidate)
    return None


def ffmpeg_available() -> bool:
    return bool(get_ffmpeg_path() or shutil.which("ffmpeg"))


def is_writable(path: Path) -> bool:
    """Klasörün gerçekten yazılabilir olup olmadığını dener."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".mediaget_write_test"
        probe.write_text("ok")
        probe.unlink()
        return True
    except Exception:
        return False


def get_download_dir():
    """
    (klasör, not) döndürür.
    Android -> /storage/emulated/0/Download, PC -> ~/Downloads.
    Yazma izni yoksa uygulamanın özel klasörüne düşer.
    """
    if ANDROID_DOWNLOAD.exists():
        target = ANDROID_DOWNLOAD
    else:
        target = Path.home() / "Downloads"

    if is_writable(target):
        return target, ""

    base = os.getenv("FLET_APP_STORAGE_DATA") or tempfile.gettempdir()
    fallback = Path(base) / "MediaGet"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback, "İzin verilmediği için uygulamanın özel klasörü kullanılıyor."


def clean(text) -> str:
    return ANSI_RE.sub("", str(text)).strip()


def fmt_duration(sec) -> str:
    if not sec:
        return "--:--"
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def pick_thumbnail(info: dict):
    url = info.get("thumbnail")
    if url:
        return url
    thumbs = info.get("thumbnails") or []
    for t in reversed(thumbs):
        if t.get("url"):
            return t["url"]
    return None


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
    except Exception:
        try:
            page.window_width = 400
            page.window_height = 800
        except Exception:
            pass

    download_dir, dir_note = get_download_dir()
    has_ffmpeg = ffmpeg_available()

    state = {
        "info": None,
        "url": "",  # analiz edilen URL (indirirken bu kullanılır)
        "mode": "video",  # video | audio
        "quality": 1080,
        "busy": False,
        "part": 1,
        "last_ui": 0.0,
    }

    def safe_update():
        try:
            page.update()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Bildirimler (SnackBar / AlertDialog) - tüm Flet sürümleri
    # ------------------------------------------------------------------
    def open_overlay(ctrl, kind):
        try:
            if hasattr(page, "show_dialog"):  # Flet >= 0.80
                page.show_dialog(ctrl)
            elif hasattr(page, "open"):  # Flet >= 0.23
                page.open(ctrl)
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

    def snack(message: str):
        open_overlay(
            ft.SnackBar(content=ft.Text(message, color=BG), bgcolor=FG, duration=3000),
            "snack",
        )

    def alert(title: str, message: str):
        dlg = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            title=ft.Text(title, color=FG, weight=ft.FontWeight.BOLD),
            content=ft.Text(message, color=MUTED, selectable=True),
        )
        dlg.actions = [ft.TextButton("Tamam", on_click=lambda e: close_dialog(dlg))]
        open_overlay(dlg, "dialog")

    # ------------------------------------------------------------------
    # Buton / chip yardımcıları (ElevatedButton API değişikliklerinden bağımsız)
    # ------------------------------------------------------------------
    def make_button(label, icon, height=50):
        txt = ft.Text(label, color=BG, size=15, weight=ft.FontWeight.BOLD)
        box = ft.Container(
            content=ft.Row(
                [ft.Icon(icon, color=BG, size=20), txt],
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=8,
            ),
            bgcolor=FG,
            border_radius=12,
            height=height,
            ink=True,
        )
        return box, txt

    def set_enabled(box, enabled: bool):
        box.opacity = 1 if enabled else 0.45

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
        expand=True,
    )

    analyze_btn, analyze_lbl = make_button("Analiz Et", ICONS.SEARCH)
    download_btn, download_lbl = make_button("İndir", ICONS.DOWNLOAD, height=54)
    download_btn.visible = False

    # Önizleme kartı (kapak: ft.Image, PIL/requests yok)
    thumb_box = ft.Container(
        height=190,
        border_radius=12,
        bgcolor=BORDER,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
    )
    title_text = ft.Text(
        "", color=FG, size=16, weight=ft.FontWeight.BOLD, max_lines=3,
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
        state["mode"] = mode
        render_options()
        safe_update()

    def set_quality(q):
        state["quality"] = q
        render_options()
        safe_update()

    def render_options():
        controls = [
            ft.Text("Format", color=MUTED, size=12),
            ft.Row(
                [chip("Video (MP4)", state["mode"] == "video",
                      lambda e: set_mode("video"), ICONS.VIDEOCAM)],
                wrap=True,
            ),
            ft.Row(
                [chip("Sadece Ses (MP3/M4A)", state["mode"] == "audio",
                      lambda e: set_mode("audio"), ICONS.MUSIC_NOTE)],
                wrap=True,
            ),
        ]
        if state["mode"] == "video":
            controls.append(ft.Text("Maksimum kalite", color=MUTED, size=12))
            controls.append(
                ft.Row(
                    [
                        chip(label, state["quality"] == q,
                             lambda e, q=q: set_quality(q))
                        for q, label in ((1080, "1080p"), (720, "720p"),
                                         (480, "480p"), (360, "360p"))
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
    progress_bar = ft.ProgressBar(value=0, color=FG, bgcolor=BORDER, height=8)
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
                ft.Row([status_text, percent_text],
                       alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                ft.Container(
                    content=progress_bar,
                    border_radius=4,
                    clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                ),
                ft.Row([speed_text, eta_text],
                       alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            ],
            spacing=10,
        ),
    )

    # Kayıt yeri bilgi etiketi
    loc_col = [
        ft.Text("Kayıt yeri", color=MUTED, size=11),
        ft.Text(str(download_dir), color=FG, size=12, selectable=True),
    ]
    if dir_note:
        loc_col.append(ft.Text(dir_note, color=MUTED, size=10, italic=True))
    location_badge = ft.Container(
        bgcolor=CARD,
        border=ft.border.all(1, BORDER),
        border_radius=12,
        padding=ft.padding.symmetric(horizontal=12, vertical=10),
        content=ft.Row(
            [
                ft.Icon(ICONS.FOLDER_OPEN, color=FG, size=18),
                ft.Column(loc_col, spacing=2, expand=True),
            ],
            spacing=10,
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
    def set_busy(busy: bool):
        state["busy"] = busy
        url_field.disabled = busy
        set_enabled(analyze_btn, not busy)
        set_enabled(download_btn, not busy)

    # ------------------------------------------------------------------
    # Analiz
    # ------------------------------------------------------------------
    def analyze_worker(url):
        try:
            opts = {
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "skip_download": True,
                "socket_timeout": 20,
                "cachedir": False,  # Android'de salt-okunur ev dizini hatasını önler
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
            if not info:
                raise RuntimeError("Video bilgisi alınamadı.")
            if info.get("entries"):  # oynatma listesi gelirse ilk videoyu al
                entries = [e for e in info["entries"] if e]
                if not entries:
                    raise RuntimeError("Listede video bulunamadı.")
                info = entries[0]

            state["info"] = info
            state["url"] = url

            thumb_url = pick_thumbnail(info)
            if thumb_url:
                thumb_box.content = ft.Image(
                    src=thumb_url, border_radius=12, fit=IMG_COVER, expand=True
                )
                thumb_box.visible = True
            else:
                thumb_box.content = None
                thumb_box.visible = False

            title_text.value = info.get("title") or "Başlıksız"
            meta_text.value = (
                f"{info.get('uploader') or info.get('channel') or 'Bilinmiyor'}"
                f"  •  {fmt_duration(info.get('duration'))}"
            )
            preview_card.visible = True
            options_card.visible = True
            download_btn.visible = True
            progress_card.visible = False
            analyze_lbl.value = "Analiz Et"
            set_busy(False)
            safe_update()
            snack("Analiz tamamlandı.")
        except Exception as ex:  # noqa: BLE001
            analyze_lbl.value = "Analiz Et"
            set_busy(False)
            safe_update()
            alert("Analiz hatası", clean(ex))

    def on_analyze(_=None):
        if state["busy"]:
            return
        url = (url_field.value or "").strip()
        if not url:
            snack("Lütfen bir bağlantı gir.")
            return
        if not url.lower().startswith(("http://", "https://")):
            snack("Geçerli bir bağlantı gir (http/https).")
            return
        set_busy(True)
        analyze_lbl.value = "Analiz ediliyor..."
        preview_card.visible = False
        options_card.visible = False
        download_btn.visible = False
        progress_card.visible = False
        safe_update()
        threading.Thread(target=analyze_worker, args=(url,), daemon=True).start()

    analyze_btn.on_click = on_analyze
    url_field.on_submit = on_analyze

    # ------------------------------------------------------------------
    # İndirme
    # ------------------------------------------------------------------
    def progress_hook(d):
        status = d.get("status")
        if status == "downloading":
            now = time.monotonic()
            if now - state["last_ui"] < 0.2:  # arayüzü boğma (5 FPS yeter)
                return
            state["last_ui"] = now

            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            if total:
                frac = done / total
            elif d.get("fragment_count"):  # HLS / DASH parçalı akışlar
                frac = (d.get("fragment_index") or 0) / d["fragment_count"]
            else:
                frac = 0
            frac = min(max(frac, 0.0), 1.0)
            speed = d.get("speed") or 0
            eta = d.get("eta")

            progress_bar.value = frac
            percent_text.value = f"{frac * 100:.1f}%"
            speed_text.value = f"{speed / 1024 / 1024:.2f} MB/s"
            eta_text.value = f"Kalan: {fmt_duration(eta) if eta is not None else '--:--'}"
            part = f" (parça {state['part']})" if state["part"] > 1 else ""
            status_text.value = f"İndiriliyor...{part}"
            safe_update()
        elif status == "finished":
            state["part"] += 1
            progress_bar.value = 1
            percent_text.value = "100%"
            eta_text.value = "Kalan: 00:00"
            status_text.value = "Dosya alındı..."
            safe_update()

    def postprocessor_hook(d):
        if d.get("status") == "started":
            progress_bar.value = None  # belirsiz (animasyonlu) çubuk
            status_text.value = "Birleştiriliyor / dönüştürülüyor..."
            safe_update()

    def build_opts():
        use_ffmpeg = ffmpeg_available()
        ffmpeg_path = get_ffmpeg_path()
        opts = {
            "outtmpl": str(download_dir / "%(title).150B [%(id)s].%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "socket_timeout": 20,
            "retries": 5,
            "fragment_retries": 5,
            "cachedir": False,
            "updatetime": False,
            "windowsfilenames": True,  # Android/FAT'ta sorunlu karakterleri temizler
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
        }
        if ffmpeg_path:
            opts["ffmpeg_location"] = ffmpeg_path

        q = state["quality"]
        if state["mode"] == "video":
            if use_ffmpeg:
                opts["format"] = f"bestvideo[height<={q}]+bestaudio/best[height<={q}]/best"
                opts["merge_output_format"] = "mp4"
            else:
                # Birleştirme gerektirmeyen tek parça akış (varsayılan 1080p)
                opts["format"] = f"best[height<={q}][ext=mp4]/best[ext=mp4]/best"
        else:
            if use_ffmpeg:
                opts["format"] = "bestaudio/best"
                opts["postprocessors"] = [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    }
                ]
            else:
                # FFmpeg yok: dönüştürme yok, doğrudan m4a / orijinal ses
                opts["format"] = "bestaudio[ext=m4a]/bestaudio/best"
        return opts

    def download_worker(url):
        try:
            download_dir.mkdir(parents=True, exist_ok=True)
            with yt_dlp.YoutubeDL(build_opts()) as ydl:
                ydl.download([url])
            progress_bar.value = 1
            percent_text.value = "100%"
            status_text.value = "Tamamlandı ✓"
            speed_text.value = "—"
            eta_text.value = "Kalan: 00:00"
            download_lbl.value = "İndir"
            set_busy(False)
            safe_update()
            alert("İndirme tamamlandı", f"Dosya şuraya kaydedildi:\n{download_dir}")
        except Exception as ex:  # noqa: BLE001
            progress_bar.value = 0
            status_text.value = "Hata oluştu"
            download_lbl.value = "İndir"
            set_busy(False)
            safe_update()
            alert("İndirme hatası", clean(ex))

    def on_download(_=None):
        if state["busy"] or not state["info"] or not state["url"]:
            return
        set_busy(True)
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
            target=download_worker, args=(state["url"],), daemon=True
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
            ft.Row([url_field]),
            analyze_btn,
            preview_card,
            options_card,
            download_btn,
            progress_card,
            location_badge,
            ffmpeg_badge,
        ],
        spacing=14,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )

    page.add(
        ft.SafeArea(
            expand=True,
            content=ft.Container(
                content=body,
                padding=ft.padding.all(16),
                bgcolor=BG,
                expand=True,
            ),
        )
    )


if __name__ == "__main__":
    ft.app(target=main)
