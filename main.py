"""
MediaGet - Flet (Flutter) mobil + masaüstü sürümü
=================================================
Kurulum (PC):
    pip install "flet>=0.21.0" yt-dlp
    python mobile_main.py

Android APK üretimi:
    pip install flet yt-dlp
    flet build apk

(pyproject.toml / requirements.txt içine:  flet, yt-dlp  yazmanız yeterlidir.
 PIL / requests / customtkinter / tkinter KULLANILMAZ.)
"""

import os
import re
import shutil
import sys
import threading
from pathlib import Path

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
ERROR = "#FF5A5A"

# Flet sürümleri arası uyumluluk (Icons / icons, ImageFit / BoxFit)
ICONS = getattr(ft, "Icons", None) or getattr(ft, "icons")
IMG_COVER = (
    ft.ImageFit.COVER if hasattr(ft, "ImageFit") else getattr(ft, "BoxFit").COVER
)


# ----------------------------------------------------------------------------
# Yardımcı fonksiyonlar
# ----------------------------------------------------------------------------
def get_ffmpeg_path():
    """Uygulama klasöründe ffmpeg varsa yolunu döndürür, yoksa None."""
    here = Path(__file__).resolve().parent
    for name in ("ffmpeg.exe", "ffmpeg"):
        candidate = here / name
        if candidate.exists():
            return str(candidate)
    return None


def ffmpeg_available():
    return bool(get_ffmpeg_path() or shutil.which("ffmpeg"))


def get_download_dir() -> Path:
    """Android ise /storage/emulated/0/Download, değilse ~/Downloads."""
    android = Path("/storage/emulated/0/Download")
    if android.exists():
        return android
    path = Path.home() / "Downloads"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return path


ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def clean(text) -> str:
    return ANSI_RE.sub("", str(text)).strip()


def fmt_duration(sec) -> str:
    if not sec:
        return "--:--"
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def fmt_eta(sec) -> str:
    if sec is None:
        return "--:--"
    return fmt_duration(sec)


# ----------------------------------------------------------------------------
# Ana uygulama
# ----------------------------------------------------------------------------
def main(page: ft.Page):
    page.title = "MediaGet"
    page.bgcolor = BG
    page.padding = 0
    page.theme_mode = ft.ThemeMode.DARK

    # Masaüstünde telefon gibi görünsün
    try:
        page.window.width = 400
        page.window.height = 800
    except Exception:
        try:
            page.window_width = 400
            page.window_height = 800
        except Exception:
            pass

    download_dir = get_download_dir()
    has_ffmpeg = ffmpeg_available()

    state = {
        "info": None,
        "mode": "video",  # video | audio
        "quality": 1080,
        "busy": False,
    }

    # ------------------------------------------------------------------
    # Bildirimler (SnackBar / AlertDialog)
    # ------------------------------------------------------------------
    def open_overlay(ctrl, kind):
        if hasattr(page, "open"):
            page.open(ctrl)
            return
        if kind == "snack":
            page.snack_bar = ctrl
        else:
            page.dialog = ctrl
        ctrl.open = True
        page.update()

    def snack(message: str):
        sb = ft.SnackBar(
            content=ft.Text(message, color=BG),
            bgcolor=FG,
            duration=3000,
        )
        open_overlay(sb, "snack")

    def alert(title: str, message: str):
        dlg = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            title=ft.Text(title, color=FG, weight=ft.FontWeight.BOLD),
            content=ft.Text(message, color=MUTED, selectable=True),
        )

        def close(_):
            dlg.open = False
            page.update()

        dlg.actions = [ft.TextButton("Tamam", on_click=close)]
        open_overlay(dlg, "dialog")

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

    analyze_btn = ft.ElevatedButton(
        "Analiz Et",
        icon=ICONS.SEARCH,
        bgcolor=FG,
        color=BG,
        height=48,
        style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=12)),
    )

    # Önizleme kartı
    thumb = ft.Image(
        src="https://placehold.co/16x9/171717/171717.png",
        border_radius=12,
        fit=IMG_COVER,
        width=340,
        height=190,
    )
    title_text = ft.Text("", color=FG, size=16, weight=ft.FontWeight.BOLD, max_lines=3,
                         overflow=ft.TextOverflow.ELLIPSIS)
    meta_text = ft.Text("", color=MUTED, size=12)
    preview_card = ft.Container(
        visible=False,
        bgcolor=CARD,
        border=ft.border.all(1, BORDER),
        border_radius=16,
        padding=12,
        content=ft.Column([thumb, title_text, meta_text], spacing=8),
    )

    # Seçenek düğmeleri (Video / Ses)
    mode_video = ft.Container()
    mode_audio = ft.Container()
    quality_row = ft.Row(spacing=8, wrap=True)

    def chip(label, selected, on_click, icon=None):
        row = [ft.Text(label, color=BG if selected else FG, size=13,
                       weight=ft.FontWeight.W_600)]
        if icon:
            row.insert(0, ft.Icon(icon, color=BG if selected else FG, size=18))
        return ft.Container(
            content=ft.Row(row, spacing=6, alignment=ft.MainAxisAlignment.CENTER,
                           tight=True),
            bgcolor=FG if selected else CARD,
            border=ft.border.all(1, FG if selected else BORDER),
            border_radius=10,
            padding=ft.padding.symmetric(horizontal=14, vertical=10),
            on_click=on_click,
            ink=True,
        )

    def set_mode(mode):
        state["mode"] = mode
        render_options()
        page.update()

    def set_quality(q):
        state["quality"] = q
        render_options()
        page.update()

    def render_options():
        mode_video.content = chip("Video (MP4)", state["mode"] == "video",
                                  lambda e: set_mode("video"), ICONS.VIDEOCAM)
        mode_audio.content = chip("Sadece Ses (MP3/M4A)", state["mode"] == "audio",
                                  lambda e: set_mode("audio"), ICONS.MUSIC_NOTE)
        quality_row.controls = []
        if state["mode"] == "video":
            for q, label in ((1080, "1080p"), (720, "720p"), (480, "480p"), (360, "360p")):
                quality_row.controls.append(
                    chip(label, state["quality"] == q, lambda e, q=q: set_quality(q))
                )
        quality_row.visible = state["mode"] == "video"

    render_options()

    options_card = ft.Container(
        visible=False,
        bgcolor=CARD,
        border=ft.border.all(1, BORDER),
        border_radius=16,
        padding=14,
        content=ft.Column(
            [
                ft.Text("Format", color=MUTED, size=12),
                ft.Row([mode_video], wrap=True),
                ft.Row([mode_audio], wrap=True),
                quality_row,
            ],
            spacing=10,
        ),
    )

    download_btn = ft.ElevatedButton(
        "İndir",
        icon=ICONS.DOWNLOAD,
        bgcolor=FG,
        color=BG,
        height=52,
        visible=False,
        style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=12)),
    )

    # İlerleme
    progress_bar = ft.ProgressBar(
        value=0, color=FG, bgcolor=BORDER, height=8, border_radius=4
    )
    percent_text = ft.Text("0%", color=FG, size=14, weight=ft.FontWeight.BOLD)
    speed_text = ft.Text("0.0 MB/s", color=MUTED, size=12)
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
                progress_bar,
                ft.Row([speed_text, eta_text],
                       alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            ],
            spacing=10,
        ),
    )

    # Kayıt yeri bilgi etiketi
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
                        ft.Text(str(download_dir), color=FG, size=12,
                                selectable=True, max_lines=2,
                                overflow=ft.TextOverflow.ELLIPSIS),
                    ],
                    spacing=1,
                    expand=True,
                ),
            ],
            spacing=10,
        ),
    )

    ffmpeg_badge = ft.Text(
        "FFmpeg bulundu • Yüksek kalite birleştirme & MP3 dönüşümü aktif"
        if has_ffmpeg
        else "FFmpeg yok • Tek parça MP4 / M4A modu (Android uyumlu)",
        color=MUTED,
        size=11,
    )

    # ------------------------------------------------------------------
    # Analiz
    # ------------------------------------------------------------------
    def set_busy(busy: bool):
        state["busy"] = busy
        analyze_btn.disabled = busy
        download_btn.disabled = busy
        url_field.disabled = busy

    def analyze_worker(url):
        try:
            opts = {
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "skip_download": True,
                "socket_timeout": 20,
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
            if info is None:
                raise RuntimeError("Video bilgisi alınamadı.")
            state["info"] = info
            thumb_url = info.get("thumbnail")
            if thumb_url:
                thumb.src = thumb_url
            thumb.visible = bool(thumb_url)
            title_text.value = info.get("title") or "Başlıksız"
            meta_text.value = (
                f"{info.get('uploader') or info.get('channel') or 'Bilinmiyor'}"
                f"  •  {fmt_duration(info.get('duration'))}"
            )
            preview_card.visible = True
            options_card.visible = True
            download_btn.visible = True
            progress_card.visible = False
            analyze_btn.text = "Analiz Et"
            set_busy(False)
            page.update()
            snack("Analiz tamamlandı.")
        except Exception as ex:  # noqa: BLE001
            analyze_btn.text = "Analiz Et"
            set_busy(False)
            page.update()
            alert("Analiz hatası", clean(ex))

    def on_analyze(_=None):
        url = (url_field.value or "").strip()
        if not url:
            snack("Lütfen bir bağlantı gir.")
            return
        if state["busy"]:
            return
        set_busy(True)
        analyze_btn.text = "Analiz ediliyor..."
        preview_card.visible = False
        options_card.visible = False
        download_btn.visible = False
        page.update()
        threading.Thread(target=analyze_worker, args=(url,), daemon=True).start()

    analyze_btn.on_click = on_analyze
    url_field.on_submit = on_analyze

    # ------------------------------------------------------------------
    # İndirme
    # ------------------------------------------------------------------
    def progress_hook(d):
        status = d.get("status")
        if status == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            frac = (done / total) if total else 0
            speed = d.get("speed") or 0
            progress_bar.value = min(max(frac, 0), 1)
            percent_text.value = f"{frac * 100:.1f}%"
            speed_text.value = f"{speed / 1024 / 1024:.2f} MB/s"
            eta_text.value = f"Kalan: {fmt_eta(d.get('eta'))}"
            status_text.value = "İndiriliyor..."
            page.update()
        elif status == "finished":
            progress_bar.value = 1
            percent_text.value = "100%"
            status_text.value = (
                "İşleniyor..." if ffmpeg_available() else "Tamamlanıyor..."
            )
            eta_text.value = "Kalan: 00:00"
            page.update()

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
            "restrictfilenames": False,
            "progress_hooks": [progress_hook],
        }
        if ffmpeg_path:
            opts["ffmpeg_location"] = ffmpeg_path

        q = state["quality"]
        if state["mode"] == "video":
            if use_ffmpeg:
                opts["format"] = (
                    f"bestvideo[height<={q}]+bestaudio/best[height<={q}]/best"
                )
                opts["merge_output_format"] = "mp4"
            else:
                # Birleştirme gerektirmeyen tek parça akış
                opts["format"] = "best[height<=1080][ext=mp4]/best[ext=mp4]/best"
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
                # FFmpeg yok: doğrudan m4a / orijinal ses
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
            download_btn.text = "İndir"
            set_busy(False)
            page.update()
            alert("İndirme tamamlandı", f"Dosya şuraya kaydedildi:\n{download_dir}")
        except Exception as ex:  # noqa: BLE001
            status_text.value = "Hata oluştu"
            download_btn.text = "İndir"
            set_busy(False)
            page.update()
            alert("İndirme hatası", clean(ex))

    def on_download(_=None):
        if state["busy"] or not state["info"]:
            return
        url = (url_field.value or "").strip()
        if not url:
            snack("Lütfen bir bağlantı gir.")
            return
        set_busy(True)
        download_btn.text = "İndiriliyor..."
        progress_bar.value = None if False else 0
        percent_text.value = "0%"
        speed_text.value = "0.00 MB/s"
        eta_text.value = "Kalan: --:--"
        status_text.value = "Başlatılıyor..."
        progress_card.visible = True
        page.update()
        threading.Thread(target=download_worker, args=(url,), daemon=True).start()

    download_btn.on_click = on_download

    # ------------------------------------------------------------------
    # Yerleşim (SafeArea + kaydırılabilir dikey Column)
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
                    ft.Text("Video & ses indirici", color=MUTED, size=12),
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
            ft.Row([analyze_btn], alignment=ft.MainAxisAlignment.END),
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
