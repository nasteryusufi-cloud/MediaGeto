import asyncio
import os
import stat
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import flet as ft
import pytest
from flet_core.connection import Connection
from flet_core.pubsub import PubSubHub
from yt_dlp.utils import DownloadCancelled

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main as app  # noqa: E402


# ---------------------------------------------------------------------------
# Sahte Flet Connection + Page yardımcıları (gerçek Flet 0.24.1 Page ile)
# ---------------------------------------------------------------------------
class FakeConnection(Connection):
    def __init__(self):
        self.pubsubhub = PubSubHub()
        self.commands = []
        self.next_id = 1
        self.clipboard = ""

    def _count_adds(self, cmd) -> int:
        if cmd.name != "add":
            return 0
        count = 1
        for child in getattr(cmd, "commands", []) or []:
            count += self._count_adds(child)
        return count

    def send_command(self, session_id, command):
        return self.send_commands(session_id, [command])

    def send_commands(self, session_id, commands):
        self.commands.extend(commands)
        results = []
        for cmd in commands:
            if cmd.name == "add":
                n = self._count_adds(cmd)
                ids = [str(i) for i in range(self.next_id, self.next_id + n)]
                self.next_id += n
                results.append(" ".join(ids))
            elif cmd.name == "getClipboard":
                results.append(self.clipboard)
            else:
                results.append("")
        return SimpleNamespace(
            results=results,
            result=results[0] if results else "",
            error="",
        )


def make_test_page():
    loop = asyncio.new_event_loop()
    conn = FakeConnection()
    page = ft.Page(conn, "test-session", loop)
    return page, conn, loop


def find_controls(root, predicate):
    matches = []
    visited = set()

    def walk(ctrl):
        if ctrl is None or id(ctrl) in visited:
            return
        visited.add(id(ctrl))
        if predicate(ctrl):
            matches.append(ctrl)
        for attr in ("content", "title"):
            child = getattr(ctrl, attr, None)
            if isinstance(child, ft.Control):
                walk(child)
        for attr in ("controls", "actions"):
            children = getattr(ctrl, attr, None)
            if isinstance(children, list):
                for c in children:
                    if isinstance(c, ft.Control):
                        walk(c)

    walk(root)
    return matches


def wait_until(cond, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return False


# ---------------------------------------------------------------------------
# Birim testleri: Saf yardımcı fonksiyonlar
# ---------------------------------------------------------------------------
def test_normalize_url_variants():
    assert app.normalize_url("") is None
    assert app.normalize_url("   ") is None
    assert app.normalize_url("merhaba dunya") is None
    assert app.normalize_url("ftp://example.com/file.mp4") is None
    assert app.normalize_url("javascript:alert(1)") is None
    assert app.normalize_url("https://") is None
    assert app.normalize_url("http://tekparca") is None

    assert app.normalize_url("https://www.youtube.com/watch?v=abc") == (
        "https://www.youtube.com/watch?v=abc"
    )
    assert app.normalize_url("youtu.be/abc123") == "https://youtu.be/abc123"
    assert (
        app.normalize_url("Harika video! https://youtu.be/abc123?si=xyz izleyin")
        == "https://youtu.be/abc123?si=xyz"
    )
    assert app.normalize_url("http://localhost:8080/video") == "http://localhost:8080/video"


def test_clean_and_truncate():
    raw = "\x1b[0;31mERROR:\x1b[0m \x1b[KVideo bulunamadı\r\n"
    assert app.clean(raw) == "ERROR: Video bulunamadı"
    long_text = "x" * 200
    assert app.truncate_text(long_text, max_len=50) == ("x" * 47 + "...")


def test_fmt_duration_and_size():
    assert app.fmt_duration(None) == "--:--"
    assert app.fmt_duration(False) == "--:--"
    assert app.fmt_duration(-5) == "--:--"
    assert app.fmt_duration("invalid") == "--:--"
    assert app.fmt_duration(0) == "00:00"
    assert app.fmt_duration(0.0) == "00:00"
    assert app.fmt_duration(65) == "01:05"
    assert app.fmt_duration(3661) == "1:01:01"

    assert app.fmt_size(0) == ""
    assert app.fmt_size(-1) == ""
    assert app.fmt_size(512) == "512 B"
    assert app.fmt_size(2 * 1024 * 1024) == "2.0 MB"


def test_pick_thumbnail():
    assert app.pick_thumbnail({"thumbnail": "https://img/a.jpg"}) == "https://img/a.jpg"
    assert (
        app.pick_thumbnail(
            {"thumbnails": [{"url": "https://img/low.jpg"}, {"url": "https://img/high.jpg"}]}
        )
        == "https://img/high.jpg"
    )
    assert app.pick_thumbnail({"thumbnails": ["bad", {}]}) is None


def test_get_ffmpeg_path_checks_executable_bit(tmp_path, monkeypatch):
    fake_main = tmp_path / "main.py"
    fake_main.write_text("# stub")
    ffmpeg_bin = tmp_path / "ffmpeg"
    ffmpeg_bin.write_text("#!/bin/sh\n")
    monkeypatch.setattr(app, "__file__", str(fake_main))

    if os.name != "nt":
        ffmpeg_bin.chmod(0o644)  # çalıştırılabilir değil
        assert app.get_ffmpeg_path() is None

        ffmpeg_bin.chmod(ffmpeg_bin.stat().st_mode | stat.S_IXUSR)
        assert app.get_ffmpeg_path() == str(ffmpeg_bin)


def test_get_download_dir_fallback(tmp_path, monkeypatch):
    ro_android = tmp_path / "android_dl"
    monkeypatch.setattr(app, "ANDROID_DOWNLOAD", ro_android)
    monkeypatch.setenv("FLET_PLATFORM", "android")
    monkeypatch.setattr(app, "is_writable", lambda p: p == tmp_path / "app_data" / "MediaGet")
    monkeypatch.setenv("FLET_APP_STORAGE_DATA", str(tmp_path / "app_data"))

    dl_dir, note = app.get_download_dir()
    assert dl_dir == tmp_path / "app_data" / "MediaGet"
    assert "özel klasör" in note


def test_available_qualities():
    info_4k = {
        "formats": [
            {"height": 360, "vcodec": "avc1", "acodec": "mp4a"},
            {"height": 1080, "vcodec": "avc1", "acodec": "none"},
            {"height": 2160, "vcodec": "vp9", "acodec": "none"},
        ]
    }
    assert app.available_qualities(info_4k, use_ffmpeg=True) == [2160, 1440, 1080, 720, 480, 360]
    assert app.available_qualities(info_4k, use_ffmpeg=False) == [360]

    info_720 = {
        "formats": [
            {"height": 720, "vcodec": "avc1", "acodec": "mp4a"},
            {"height": 360, "vcodec": "avc1", "acodec": "mp4a"},
        ]
    }
    assert app.available_qualities(info_720, use_ffmpeg=True) == [720, 480, 360]
    assert app.available_qualities({}, use_ffmpeg=True) == [1080, 720, 480, 360]


def test_resolve_entry_info_is_lazy_and_resolves_stub():
    yielded = []

    def gen():
        yielded.append(1)
        yield {"_type": "url", "url": "https://example.com/v1"}
        yielded.append(2)
        yield {"_type": "url", "url": "https://example.com/v2"}

    class FakeYdl:
        def extract_info(self, url, download=False):
            assert url == "https://example.com/v1"
            return {
                "title": "İlk Video",
                "webpage_url": "https://example.com/v1",
                "formats": [{"height": 720}],
            }

    entry, target_url = app.resolve_entry_info(
        FakeYdl(), {"_type": "playlist", "entries": gen()}, "https://example.com/playlist"
    )
    assert yielded == [1]  # ikinci giriş kesinlikle çekilmedi
    assert entry["title"] == "İlk Video"
    assert target_url == "https://example.com/v1"


def test_cleanup_partial_files(tmp_path):
    part1 = tmp_path / "video.mp4.part"
    ytdl1 = tmp_path / "video.mp4.ytdl"
    finished = tmp_path / "complete.mp4"
    part1.write_bytes(b"123")
    ytdl1.write_bytes(b"abc")
    finished.write_bytes(b"real-video")

    app.cleanup_partial_files([str(tmp_path / "video.mp4"), str(part1), str(finished)])
    assert not part1.exists()
    assert not ytdl1.exists()
    assert finished.exists()


def test_build_ydl_opts_paths_and_formats(tmp_path):
    dl_dir = tmp_path / "100%valid_dir"
    opts_v_ff = app.build_ydl_opts(
        dl_dir, mode="video", quality=1080, use_ffmpeg=True, ffmpeg_path="/usr/bin/ffmpeg"
    )
    assert opts_v_ff["paths"] == {"home": str(dl_dir), "temp": str(dl_dir)}
    assert opts_v_ff["outtmpl"] == "%(title).150B [%(id)s].%(ext)s"
    assert opts_v_ff["merge_output_format"] == "mp4"
    assert "vcodec^=avc1" in opts_v_ff["format"]

    opts_v_noff = app.build_ydl_opts(dl_dir, mode="video", quality=480, use_ffmpeg=False, ffmpeg_path="")
    assert opts_v_noff["format"].startswith("best[height<=480][ext=mp4]/best[height<=480]/")

    opts_a_320 = app.build_ydl_opts(
        dl_dir, mode="audio", quality=1080, audio_format="mp3_320", use_ffmpeg=True, ffmpeg_path="/usr/bin/ffmpeg"
    )
    assert opts_a_320["postprocessors"][0]["preferredquality"] == "320"

    opts_a_m4a = app.build_ydl_opts(
        dl_dir, mode="audio", quality=1080, audio_format="m4a", use_ffmpeg=True, ffmpeg_path="/usr/bin/ffmpeg"
    )
    assert "postprocessors" not in opts_a_m4a
    assert "m4a" in opts_a_m4a["format"]


# ---------------------------------------------------------------------------
# Entegrasyon testleri: Gerçek Flet Page + sahte yt-dlp
# ---------------------------------------------------------------------------
def test_ui_init_and_snackbar_uses_page_open(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "get_download_dir", lambda: (tmp_path, ""))
    page, conn, loop = make_test_page()
    try:
        show_dialog_calls = []
        orig_show_dialog = page.show_dialog
        page.show_dialog = lambda d: show_dialog_calls.append(d) or orig_show_dialog(d)

        app.main(page)

        # ProgressBar bar_height=8 kullanmalı
        pbs = find_controls(page.views[0], lambda c: isinstance(c, ft.ProgressBar))
        assert len(pbs) == 1
        assert pbs[0].bar_height == 8

        # Boş link ile Analiz Et tıklandığında SnackBar page.open ile açılmalı (show_dialog değil)
        analyze_btns = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Container)
            and c.on_click is not None
            and any(
                isinstance(t, ft.Text) and t.value == "Analiz Et"
                for t in find_controls(c, lambda x: isinstance(x, ft.Text))
            ),
        )
        assert analyze_btns
        analyze_btns[0].on_click(None)

        assert show_dialog_calls == []
        snacks = [c for c in page.overlay if isinstance(c, ft.SnackBar)]
        assert len(snacks) == 1
        assert snacks[0].content.value == "Lütfen bir bağlantı gir."
    finally:
        loop.close()


def test_ui_analyze_stale_clear_and_download_flow(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "get_download_dir", lambda: (tmp_path, ""))
    monkeypatch.setattr(app, "ffmpeg_available", lambda: True)
    monkeypatch.setattr(app, "get_ffmpeg_path", lambda: "/usr/bin/ffmpeg")

    downloaded_urls = []

    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def extract_info(self, url, download=False):
            return {
                "_type": "playlist",
                "entries": [
                    {
                        "id": "v123",
                        "title": "Test Videosu",
                        "uploader": "Test Kanal",
                        "duration": 125,
                        "thumbnail": "https://img.example.com/thumb.jpg",
                        "webpage_url": "https://www.youtube.com/watch?v=v123",
                        "formats": [
                            {"height": 720, "vcodec": "avc1", "acodec": "mp4a"},
                            {"height": 2160, "vcodec": "vp9", "acodec": "none"},
                        ],
                    }
                ],
            }

        def download(self, urls):
            downloaded_urls.extend(urls)
            phooks = self.opts.get("progress_hooks") or []
            pphooks = self.opts.get("postprocessor_hooks") or []
            for h in phooks:
                h({"status": "downloading", "downloaded_bytes": 50, "total_bytes": 100, "speed": 1024 * 1024, "eta": 1})
                h({"status": "finished", "filename": str(tmp_path / "Test Videosu [v123].f137.mp4")})
            for h in pphooks:
                h({"status": "started"})
                h({"status": "finished", "info_dict": {"filepath": str(tmp_path / "Test Videosu [v123].mp4")}})
            return 0

    monkeypatch.setattr(app.yt_dlp, "YoutubeDL", FakeYDL)

    page, conn, loop = make_test_page()
    try:
        app.main(page)
        tf = find_controls(page.views[0], lambda c: isinstance(c, ft.TextField))[0]
        tf.value = "https://youtu.be/v123"

        analyze_btn = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Container)
            and c.on_click is not None
            and any(
                isinstance(t, ft.Text) and t.value == "Analiz Et"
                for t in find_controls(c, lambda x: isinstance(x, ft.Text))
            ),
        )[0]
        download_btn = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Container)
            and c.on_click is not None
            and any(
                isinstance(t, ft.Text) and t.value == "İndir"
                for t in find_controls(c, lambda x: isinstance(x, ft.Text))
            ),
        )[0]

        analyze_btn.on_click(None)
        assert wait_until(lambda: download_btn.visible is True)

        # Thumbnail Row içinde sarmalanmış olmalı (Container'ın doğrudan expand=True çocuğu değil)
        imgs = find_controls(page.views[0], lambda c: isinstance(c, ft.Image))
        assert len(imgs) == 1
        assert isinstance(imgs[0].parent, ft.Row)

        # Sadece boşluk eklendiğinde (aynı link) önizleme korunmalı
        tf.value = " https://youtu.be/v123 "
        tf.on_change(None)
        assert download_btn.visible is True

        # İndir tıklanınca playlist URL'si yerine tekil video URL'si indirilmeli
        download_btn.on_click(None)
        assert wait_until(
            lambda: any(
                isinstance(c, ft.AlertDialog) and c.open is True
                for c in page.overlay
            )
        )
        dlgs = [c for c in page.overlay if isinstance(c, ft.AlertDialog)]
        assert downloaded_urls == ["https://www.youtube.com/watch?v=v123"]
        assert "Test Videosu [v123].mp4" in dlgs[0].content.value

        # Farklı URL yazılınca eski önizleme temizlenmeli
        tf.value = "https://youtu.be/other999"
        tf.on_change(None)
        assert download_btn.visible is False
    finally:
        loop.close()


def test_ui_download_cancel_and_nonzero_exit(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "get_download_dir", lambda: (tmp_path, ""))
    part_file = tmp_path / "video.mp4.part"
    part_file.write_bytes(b"partial")

    started_evt = threading.Event()
    proceed_evt = threading.Event()

    class CancelYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def extract_info(self, url, download=False):
            return {
                "id": "v1",
                "title": "Uzun Video",
                "uploader": "Kanal",
                "duration": 600,
                "webpage_url": url,
                "formats": [{"height": 720, "vcodec": "avc1", "acodec": "mp4a"}],
            }

        def download(self, urls):
            started_evt.set()
            assert proceed_evt.wait(timeout=3.0)
            for h in self.opts.get("progress_hooks") or []:
                h({
                    "status": "downloading",
                    "downloaded_bytes": 10,
                    "total_bytes": 0,
                    "tmpfilename": str(part_file),
                })
            return 0

    monkeypatch.setattr(app.yt_dlp, "YoutubeDL", CancelYDL)

    page, conn, loop = make_test_page()
    try:
        app.main(page)
        tf = find_controls(page.views[0], lambda c: isinstance(c, ft.TextField))[0]
        tf.value = "https://example.com/watch?v=1"

        analyze_btn = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Container)
            and c.on_click is not None
            and any(
                isinstance(t, ft.Text) and t.value == "Analiz Et"
                for t in find_controls(c, lambda x: isinstance(x, ft.Text))
            ),
        )[0]
        download_btn = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Container)
            and c.on_click is not None
            and any(
                isinstance(t, ft.Text) and t.value == "İndir"
                for t in find_controls(c, lambda x: isinstance(x, ft.Text))
            ),
        )[0]
        cancel_btn = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Container)
            and c.on_click is not None
            and any(
                isinstance(t, ft.Text) and t.value == "İptal Et"
                for t in find_controls(c, lambda x: isinstance(x, ft.Text))
            ),
        )[0]

        analyze_btn.on_click(None)
        assert wait_until(lambda: download_btn.visible is True)

        download_btn.on_click(None)
        assert started_evt.wait(timeout=2.0)
        assert cancel_btn.visible is True

        cancel_btn.on_click(None)
        proceed_evt.set()

        assert wait_until(lambda: cancel_btn.visible is False)
        assert not part_file.exists()  # yarım kalan .part temizlenmiş olmalı
        snacks = [c for c in page.overlay if isinstance(c, ft.SnackBar)]
        assert snacks and snacks[0].content.value == "İndirme iptal edildi."
    finally:
        loop.close()


def test_ui_download_silent_nonzero_retcode_reports_error(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "get_download_dir", lambda: (tmp_path, ""))

    class FailingYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def extract_info(self, url, download=False):
            return {
                "id": "v2",
                "title": "Hatalı Video",
                "uploader": "Kanal",
                "duration": 10,
                "webpage_url": url,
                "formats": [{"height": 360, "vcodec": "avc1", "acodec": "mp4a"}],
            }

        def download(self, urls):
            logger = self.opts.get("logger")
            if logger:
                logger.error("ERROR: Video unavailable")
            return 1  # UnavailableVideoError gibi exception fırlatmadan 1 döner

    monkeypatch.setattr(app.yt_dlp, "YoutubeDL", FailingYDL)

    page, conn, loop = make_test_page()
    try:
        app.main(page)
        tf = find_controls(page.views[0], lambda c: isinstance(c, ft.TextField))[0]
        tf.value = "https://example.com/watch?v=2"

        analyze_btn = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Container)
            and c.on_click is not None
            and any(
                isinstance(t, ft.Text) and t.value == "Analiz Et"
                for t in find_controls(c, lambda x: isinstance(x, ft.Text))
            ),
        )[0]
        download_btn = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Container)
            and c.on_click is not None
            and any(
                isinstance(t, ft.Text) and t.value == "İndir"
                for t in find_controls(c, lambda x: isinstance(x, ft.Text))
            ),
        )[0]

        analyze_btn.on_click(None)
        assert wait_until(lambda: download_btn.visible is True)

        download_btn.on_click(None)
        assert wait_until(
            lambda: any(
                isinstance(c, ft.AlertDialog) and c.open is True
                for c in page.overlay
            )
        )
        dlgs = [c for c in page.overlay if isinstance(c, ft.AlertDialog)]
        assert dlgs[0].title.value == "İndirme hatası"
        assert "Video unavailable" in dlgs[0].content.value
    finally:
        loop.close()


def test_ui_paste_clear_and_dir_picker(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "get_download_dir", lambda: (tmp_path, ""))
    page, conn, loop = make_test_page()
    try:
        app.main(page)
        tf = find_controls(page.views[0], lambda c: isinstance(c, ft.TextField))[0]

        paste_btn = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Container) and c.tooltip == "Panodan yapıştır",
        )[0]
        clear_btn = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Container) and c.tooltip == "Temizle",
        )[0]

        # Pano boş iken uyarı
        clipboard_val = {"text": ""}
        monkeypatch.setattr(page, "get_clipboard", lambda: clipboard_val["text"])
        paste_btn.on_click(None)
        snacks = [c for c in page.overlay if isinstance(c, ft.SnackBar)]
        assert snacks and snacks[-1].content.value == "Pano boş."

        # Paylaşım metninden link ayıklanıp temizle butonu görünür olmalı
        clipboard_val["text"] = "Şu videoya bak: https://youtu.be/xyz999"
        paste_btn.on_click(None)
        assert tf.value == "https://youtu.be/xyz999"
        assert clear_btn.visible is True

        clear_btn.on_click(None)
        assert tf.value == ""
        assert clear_btn.visible is False

        # FilePicker ile yazılabilir klasöre geçiş
        new_dir = tmp_path / "custom_dl"
        pickers = [c for c in page.overlay if isinstance(c, ft.FilePicker)]
        assert len(pickers) == 1
        pickers[0].on_result(SimpleNamespace(path=str(new_dir)))
        assert new_dir.exists()
        path_texts = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Text) and c.value == str(new_dir),
        )
        assert path_texts

        # Yazılamayan klasörde reddedilmeli
        monkeypatch.setattr(app, "is_writable", lambda p: False)
        bad_dir = tmp_path / "readonly"
        pickers[0].on_result(SimpleNamespace(path=str(bad_dir)))
        assert snacks[-1].content.value == "Seçilen klasöre yazma izni yok."
    finally:
        loop.close()


def test_ui_analyze_cancel_and_busy_guards(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "get_download_dir", lambda: (tmp_path, ""))
    started = threading.Event()
    finish = threading.Event()

    class SlowYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def extract_info(self, url, download=False):
            started.set()
            finish.wait(timeout=3.0)
            return {
                "id": "late",
                "title": "Geç Gelen Video",
                "uploader": "Kanal",
                "duration": 60,
                "webpage_url": url,
                "formats": [{"height": 720, "vcodec": "avc1", "acodec": "mp4a"}],
            }

    monkeypatch.setattr(app.yt_dlp, "YoutubeDL", SlowYDL)

    page, conn, loop = make_test_page()
    try:
        app.main(page)
        tf = find_controls(page.views[0], lambda c: isinstance(c, ft.TextField))[0]
        tf.value = "https://example.com/slow"

        analyze_btn = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Container)
            and c.on_click is not None
            and any(
                isinstance(t, ft.Text) and t.value == "Analiz Et"
                for t in find_controls(c, lambda x: isinstance(x, ft.Text))
            ),
        )[0]
        cancel_btn = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Container)
            and c.on_click is not None
            and any(
                isinstance(t, ft.Text) and t.value == "İptal Et"
                for t in find_controls(c, lambda x: isinstance(x, ft.Text))
            ),
        )[0]
        download_btn = find_controls(
            page.views[0],
            lambda c: isinstance(c, ft.Container)
            and c.on_click is not None
            and any(
                isinstance(t, ft.Text) and t.value == "İndir"
                for t in find_controls(c, lambda x: isinstance(x, ft.Text))
            ),
        )[0]

        analyze_btn.on_click(None)
        assert started.wait(timeout=2.0)
        assert analyze_btn.disabled is True
        assert cancel_btn.visible is True

        # Analiz iptal edilsin
        cancel_btn.on_click(None)
        assert analyze_btn.disabled is False
        assert cancel_btn.visible is False

        # Arka plan iş parçacığı geç bitse bile iptal edilen işi UI'a basmamalı
        finish.set()
        time.sleep(0.15)
        assert download_btn.visible is False
    finally:
        loop.close()

