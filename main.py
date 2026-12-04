from __future__ import annotations

import json
import os
import re
import shutil
import sys
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import Qt, QThread, Signal, QStandardPaths, QPropertyAnimation, QEasingCurve, QTimer
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QLineEdit, QComboBox, QFrame, QStackedWidget, QProgressBar,
    QListWidget, QListWidgetItem, QFileDialog, QMessageBox, QButtonGroup,
    QGridLayout, QScrollArea, QSizePolicy, QGraphicsOpacityEffect, QTextEdit,
)
import yt_dlp
from features import ConverterWorker, SummaryWorker, SubtitleWorker, convert_file, ffmpeg_exe, load_gemini_key, save_gemini_key
from pixora_updates import UpdateCheckWorker, UpdateDownloadWorker

APP_NAME = "PIXORA"
APP_VERSION = "0.3.0"
APP_DIR = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "PIXORA"
APP_DIR.mkdir(parents=True, exist_ok=True)
HISTORY_FILE = APP_DIR / "history.json"
SETTINGS_FILE = APP_DIR / "settings.json"


def update_settings() -> dict:
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def desktop_download_dir() -> Path:
    desktop = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation))
    target = desktop / "PIXORA İndirilenler"
    target.mkdir(parents=True, exist_ok=True)
    return target


def ffmpeg_path() -> str | None:
    if getattr(sys,"frozen",False):
        sibling=Path(sys.executable).with_name("ffmpeg.exe")
        if sibling.exists(): return str(sibling)
    bundled = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "ffmpeg" / "ffmpeg.exe"
    return str(bundled) if bundled.exists() else (ffmpeg_exe() or None)


class MediaWorker(QThread):
    progress = Signal(dict)
    analyzed = Signal(dict)
    completed = Signal(dict)
    failed = Signal(str)
    stage = Signal(str)

    def __init__(self, url: str, action: str, kind="video", quality="1080p", out_format="MP4", target_dir=None):
        super().__init__()
        self.url, self.action, self.kind = url, action, kind
        self.quality, self.out_format = quality, out_format
        self.target_dir = target_dir

    def run(self):
        try:
            parsed = urlparse(self.url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError("Geçerli bir http:// veya https:// bağlantısı gir.")
            if self.action == "analyze":
                self.stage.emit("Bağlantı inceleniyor…")
                opts = {"quiet": True, "no_warnings": True, "skip_download": True,
                        "noplaylist": True, "extract_flat": False, "socket_timeout": 20}
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(self.url, download=False)
                if info.get("entries"):
                    info = next((e for e in info["entries"] if e), info)
                self.analyzed.emit({"title": info.get("title") or "Medya", "duration": info.get("duration"),
                                    "extractor": info.get("extractor_key", "Medya sitesi"),
                                    "thumbnail": info.get("thumbnail"), "formats": len(info.get("formats") or [])})
                return

            folder = Path(self.target_dir) if self.target_dir else desktop_download_dir()
            folder.mkdir(parents=True, exist_ok=True)
            has_ffmpeg = bool(ffmpeg_path())
            height = int(re.sub(r"\D", "", self.quality) or "1080")
            if self.kind == "audio":
                fmt, post = "bestaudio[ext=m4a]/bestaudio/best", []
            elif has_ffmpeg:
                if self.out_format == "MP4":
                    fmt = f"bestvideo[ext=mp4][height<={height}]+bestaudio[ext=m4a]/best[ext=mp4][height<={height}]/best[ext=mp4]"
                elif self.out_format == "WebM":
                    fmt = f"bestvideo[ext=webm][height<={height}]+bestaudio[ext=webm]/best[ext=webm][height<={height}]/best[ext=webm]"
                else:
                    fmt = f"bestvideo[height<={height}]+bestaudio/best[height<={height}]/best"
                post = []
            else:
                fmt = f"best[ext=mp4][height<={height}]/best[height<={height}]/best"
                post = []
            working = tempfile.TemporaryDirectory(prefix=".pixora-",dir=str(folder))
            template = str(Path(working.name) / "%(title).180B.%(ext)s")

            def hook(d):
                status = d.get("status")
                if status == "downloading":
                    total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                    done = d.get("downloaded_bytes") or 0
                    pct = int(done * 100 / total) if total else 0
                    self.progress.emit({"percent": max(0, min(100, pct)), "speed": d.get("speed"),
                                        "eta": d.get("eta"), "filename": d.get("filename", "")})
                elif status == "finished":
                    self.progress.emit({"percent": 100, "speed": None, "eta": None, "filename": d.get("filename", "")})

            opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "format": fmt,
                    "outtmpl": template, "progress_hooks": [hook], "overwrites": False,
                    "continuedl": True, "socket_timeout": 20, "retries": 3, "fragment_retries": 3,
                    "windowsfilenames": True, "postprocessors": post}
            if has_ffmpeg:
                opts["ffmpeg_location"] = ffmpeg_path()
                if self.kind == "video":
                    opts["merge_output_format"] = self.out_format.lower()
            self.stage.emit("İndirme başlatılıyor…")
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(self.url, download=True)
            candidates=[p for p in Path(working.name).iterdir() if p.is_file() and not p.name.endswith((".part",".ytdl"))]
            if not candidates: raise RuntimeError("İndirme tamamlandı ancak çıktı dosyası bulunamadı.")
            source_path=max(candidates,key=lambda p:p.stat().st_size)
            desired_ext={"MP3":".mp3","M4A":".m4a","WAV":".wav","FLAC":".flac"}.get(self.out_format,"."+self.out_format.lower())
            safe_title=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',str(info.get("title") or source_path.stem)).strip(" .")[:170] or "PIXORA medya"
            target=folder/(safe_title+desired_ext); n=2
            while target.exists():
                target=folder/(f"{safe_title} ({n})"+desired_ext); n+=1
            if source_path.suffix.lower()!=desired_ext:
                self.stage.emit(f"Medya {self.out_format} biçimine hazırlanıyor…")
                convert_file(str(source_path),str(target),self.quality,"192 kbps")
            else:
                shutil.move(str(source_path),str(target))
            path=str(target)
            working.cleanup()
            self.completed.emit({"title": info.get("title") or Path(path).name,
                                 "path": path, "kind": self.kind, "format": self.out_format})
        except Exception as exc:
            try:
                if "working" in locals(): working.cleanup()
            except Exception: pass
            self.failed.emit(str(exc).replace("\\n", " "))


class PixoraWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PIXORA — Medya İndirici")
        self.setMinimumSize(1020, 700)
        self.resize(1280, 820)
        icon_file = Path(__file__).with_name("assets") / "pixora.ico"
        if icon_file.exists():
            self.setWindowIcon(QIcon(str(icon_file)))
        self.worker = None
        self.media_info = None
        self.jobs = 0
        self.update_worker = None
        self.update_download_worker = None
        self.update_release = None
        self._update_check_silent = False
        self.setStyleSheet(STYLE)
        shell = QWidget(); root = QHBoxLayout(shell); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(0)
        self.setCentralWidget(shell)
        self.sidebar = QWidget(); self.sidebar.setObjectName("sidebar"); self.sidebar.setFixedWidth(235)
        side = QVBoxLayout(self.sidebar); side.setContentsMargins(15, 24, 15, 18); side.setSpacing(7)
        brand = QHBoxLayout(); mark = QLabel("P"); mark.setObjectName("logoMark"); word = QLabel("PIXORA"); word.setObjectName("brand")
        brand.addWidget(mark); brand.addWidget(word); brand.addStretch(); side.addLayout(brand); side.addSpacing(27)
        cap = QLabel("ÇALIŞMA ALANI"); cap.setObjectName("navCaption"); side.addWidget(cap)
        self.nav_group = QButtonGroup(self); self.nav_group.setExclusive(True); self.nav_buttons=[]
        for i, (icon, label) in enumerate([("⌂", "Genel Bakış"), ("⇩", "Medya İndirici"), ("⟳", "Dönüştürücü"), ("✧", "AI Video Özeti"), ("▤", "AI Altyazı"), ("◷", "İndirme Geçmişi"), ("⚙", "Ayarlar")]):
            b=QPushButton(f"{icon}     {label}"); b.setObjectName("navButton"); b.setCheckable(True); b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.nav_group.addButton(b, i); side.addWidget(b); self.nav_buttons.append(b)
        self.nav_buttons[0].setChecked(True); side.addStretch()
        local_note=QFrame(); local_note.setObjectName("localCard"); lv=QVBoxLayout(local_note); lv.setContentsMargins(13,12,13,12)
        local_title=QLabel("●  Yerel uygulama"); local_title.setObjectName("localTitle"); local_desc=QLabel("Hesap yok. Dosyaların\nbilgisayarında kalır."); local_desc.setObjectName("mutedSmall"); lv.addWidget(local_title); lv.addWidget(local_desc); side.addWidget(local_note)
        root.addWidget(self.sidebar)
        area=QWidget(); area.setObjectName("contentArea"); col=QVBoxLayout(area); col.setContentsMargins(34,24,34,27); col.setSpacing(18); root.addWidget(area,1)
        top=QHBoxLayout(); self.breadcrumb=QLabel("PIXORA   /   Genel Bakış"); self.breadcrumb.setObjectName("breadcrumb"); top.addWidget(self.breadcrumb); top.addStretch()
        self.support_btn=QPushButton("◎  Desteklenen siteler"); self.support_btn.setObjectName("outlineButton"); self.support_btn.clicked.connect(self.show_sites); top.addWidget(self.support_btn)
        self.settings_btn=QPushButton("⚙"); self.settings_btn.setObjectName("iconButton"); self.settings_btn.clicked.connect(lambda:self.show_page(6)); top.addWidget(self.settings_btn)
        col.addLayout(top)
        self.pages=QStackedWidget(); col.addWidget(self.pages,1)
        self.pages.addWidget(self.build_home())
        self.pages.addWidget(self.build_download())
        self.pages.addWidget(self.build_converter())
        self.pages.addWidget(self.build_summary_page())
        self.pages.addWidget(self.build_subtitle_page())
        self.pages.addWidget(self.build_history())
        self.pages.addWidget(self.build_settings())
        self.nav_group.idClicked.connect(self.show_page)
        QTimer.singleShot(1800, self.auto_check_updates)

    def build_home(self):
        page=QWidget(); v=QVBoxLayout(page); v.setContentsMargins(0,0,0,0); v.setSpacing(17)
        v.addWidget(self.heading("MEDYA STÜDYON", "Tekrar hoş geldin 👋", "Bağlantını ekle, indirme seçeneklerini belirle ve kaydet."))
        form=self.build_link_card(); v.addWidget(form)
        metrics=QGridLayout(); metrics.setSpacing(12)
        self.total_label=self.build_metric_card("⇩", "Toplam indirme", str(len(self.history_data())))
        self.folder_label=self.build_metric_card("▣", "İndirme klasörü", "Masaüstü")
        self.status_label=self.build_metric_card("◉", "Durum", "Hazır")
        for i,w in enumerate([self.total_label,self.folder_label,self.status_label]): metrics.addWidget(w,0,i)
        v.addLayout(metrics)
        row=QHBoxLayout(); title=QLabel("Son indirilenler"); title.setObjectName("sectionTitle"); row.addWidget(title); row.addStretch(); more=QPushButton("Geçmişi aç  →"); more.setObjectName("textButton"); more.clicked.connect(lambda:self.show_page(3)); row.addWidget(more); v.addLayout(row)
        self.recent_list=QListWidget(); self.recent_list.setObjectName("recentList"); self.fill_history_list(self.recent_list, limit=5); v.addWidget(self.recent_list,1)
        return page

    def build_link_card(self):
        card=QFrame(); card.setObjectName("heroCard"); v=QVBoxLayout(card); v.setContentsMargins(22,19,22,20); v.setSpacing(13)
        h=QHBoxLayout(); title=QLabel("Bir bağlantıdan başlayalım"); title.setObjectName("cardTitle"); h.addWidget(title); h.addStretch(); hint=QLabel("YouTube · TikTok · Instagram · Facebook ve daha fazlası"); hint.setObjectName("mutedSmall"); h.addWidget(hint); v.addLayout(h)
        line=QHBoxLayout(); url_edit=QLineEdit(); url_edit.setPlaceholderText("Video veya ses bağlantısını buraya yapıştır"); url_edit.setClearButtonEnabled(True); line.addWidget(url_edit,1)
        paste=QPushButton("Yapıştır"); paste.setObjectName("outlineButton"); paste.clicked.connect(lambda _=False, field=url_edit: self.paste_url(field)); line.addWidget(paste)
        analyze=QPushButton("Bağlantıyı analiz et  →"); analyze.setObjectName("primaryButton"); analyze.clicked.connect(lambda _=False, field=url_edit: self.analyze_url(field)); line.addWidget(analyze); v.addLayout(line)
        info_label=QLabel("İndirmeler Masaüstü’ndeki PIXORA İndirilenler klasörüne kaydedilir."); info_label.setObjectName("mutedSmall"); v.addWidget(info_label)
        if not hasattr(self, "url_inputs"):
            self.url_inputs=[]
        self.url_inputs.append(url_edit)
        # The second form belongs to the dedicated downloader screen.
        if len(self.url_inputs)==2:
            self.url_edit=url_edit; self.analyze_btn=analyze; self.info_label=info_label
        return card

    def build_download(self):
        page=QWidget(); v=QVBoxLayout(page); v.setContentsMargins(0,0,0,0); v.setSpacing(16)
        v.addWidget(self.heading("MEDYA İNDİRİCİ", "Bağlantıdan medya indir", "PIXORA desteklenen bağlantıyı analiz edip uygun seçenekleri gösterir."))
        v.addWidget(self.build_link_card())
        opts=QFrame(); opts.setObjectName("card"); grid=QGridLayout(opts); grid.setContentsMargins(20,18,20,18); grid.setHorizontalSpacing(15); grid.setVerticalSpacing(8)
        lab=QLabel("İndirme seçenekleri"); lab.setObjectName("cardTitle"); grid.addWidget(lab,0,0,1,4)
        for i,t in enumerate(["İÇERİK", "KALİTE", "BİÇİM", "KAYIT YERİ"]):
            l=QLabel(t); l.setObjectName("navCaption"); grid.addWidget(l,1,i)
        self.kind_combo=QComboBox(); self.kind_combo.addItems(["Video", "Ses"])
        self.quality_combo=QComboBox(); self.quality_combo.addItems(["En yüksek", "2160p (4K)", "1440p", "1080p", "720p", "480p", "360p"])
        self.format_combo=QComboBox(); self.format_combo.addItems(["MP4", "MKV", "WebM"])
        self.kind_combo.currentIndexChanged.connect(self.update_format_options)
        self.dest_label=QLabel(str(desktop_download_dir())); self.dest_label.setObjectName("pathLabel"); self.dest_label.setWordWrap(True)
        self.browse_btn=QPushButton("Seç…"); self.browse_btn.setObjectName("outlineButton"); self.browse_btn.clicked.connect(self.choose_folder)
        grid.addWidget(self.kind_combo,2,0); grid.addWidget(self.quality_combo,2,1); grid.addWidget(self.format_combo,2,2)
        destrow=QHBoxLayout(); destrow.addWidget(self.dest_label,1); destrow.addWidget(self.browse_btn); destwrap=QWidget(); destwrap.setLayout(destrow); grid.addWidget(destwrap,2,3)
        v.addWidget(opts)
        self.media_card=QFrame(); self.media_card.setObjectName("card"); mv=QVBoxLayout(self.media_card); mv.setContentsMargins(20,17,20,17)
        self.media_title=QLabel("Henüz bağlantı analiz edilmedi"); self.media_title.setObjectName("cardTitle"); mv.addWidget(self.media_title)
        self.media_sub=QLabel("Yukarıya bağlantı yapıştırıp ‘Bağlantıyı analiz et’ düğmesine bas."); self.media_sub.setObjectName("mutedSmall"); mv.addWidget(self.media_sub)
        v.addWidget(self.media_card)
        progressrow=QHBoxLayout(); self.progress_text=QLabel("İndirmeye hazır"); self.progress_text.setObjectName("mutedSmall"); progressrow.addWidget(self.progress_text); progressrow.addStretch(); self.percent_label=QLabel(""); self.percent_label.setObjectName("accentText"); progressrow.addWidget(self.percent_label); v.addLayout(progressrow)
        self.progress_bar=QProgressBar(); self.progress_bar.setValue(0); self.progress_bar.setTextVisible(False); self.progress_bar.setFixedHeight(7); v.addWidget(self.progress_bar)
        self.download_btn=QPushButton("⇩     İndirmeyi başlat"); self.download_btn.setObjectName("primaryButton"); self.download_btn.setFixedHeight(46); self.download_btn.clicked.connect(self.start_download); v.addWidget(self.download_btn)
        v.addStretch(); return page

    def build_converter(self):
        page=QWidget(); v=QVBoxLayout(page); v.setContentsMargins(0,0,0,0); v.setSpacing(16)
        v.addWidget(self.heading("MEDYA ARAÇLARI", "Medya dönüştürücü", "Video ve ses dosyalarını cihazında MP4, MKV, WebM, MP3, WAV ve FLAC biçimlerine çevir."))
        card=QFrame(); card.setObjectName("card"); form=QGridLayout(card); form.setContentsMargins(20,20,20,20); form.setHorizontalSpacing(12); form.setVerticalSpacing(13)
        title=QLabel("Dönüştürülecek dosya"); title.setObjectName("cardTitle"); form.addWidget(title,0,0,1,3)
        self.convert_source=QLineEdit(); self.convert_source.setPlaceholderText("Bilgisayardan video veya ses seç…"); form.addWidget(self.convert_source,1,0,1,2)
        choose=QPushButton("Dosya seç"); choose.setObjectName("outlineButton"); choose.clicked.connect(self.choose_convert_source); form.addWidget(choose,1,2)
        self.convert_format=QComboBox(); self.convert_format.addItems(["MP4", "MKV", "MOV", "WebM", "MP3", "WAV", "FLAC", "AAC", "M4A", "OPUS"])
        self.convert_quality=QComboBox(); self.convert_quality.addItems(["Kaynağı koru", "2160p (4K)", "1440p", "1080p", "720p", "480p", "360p"])
        self.convert_bitrate=QComboBox(); self.convert_bitrate.addItems(["128 kbps", "192 kbps", "256 kbps", "320 kbps"])
        for c,t in enumerate(["ÇIKIŞ BİÇİMİ","ÇÖZÜNÜRLÜK","SES KALİTESİ"]):
            label=QLabel(t); label.setObjectName("navCaption"); form.addWidget(label,2,c)
        form.addWidget(self.convert_format,3,0); form.addWidget(self.convert_quality,3,1); form.addWidget(self.convert_bitrate,3,2)
        v.addWidget(card)
        self.convert_status=QLabel("Dosya seçip dönüştürmeyi başlat."); self.convert_status.setObjectName("mutedSmall"); v.addWidget(self.convert_status)
        self.convert_progress=QProgressBar(); self.convert_progress.setRange(0,100); self.convert_progress.setValue(0); self.convert_progress.setTextVisible(False); self.convert_progress.setFixedHeight(7); v.addWidget(self.convert_progress)
        self.convert_btn=QPushButton("⟳     Dönüştür"); self.convert_btn.setObjectName("primaryButton"); self.convert_btn.setFixedHeight(46); self.convert_btn.clicked.connect(self.start_convert); v.addWidget(self.convert_btn)
        v.addStretch(); return page

    def build_summary_page(self):
        page=QWidget(); v=QVBoxLayout(page); v.setContentsMargins(0,0,0,0); v.setSpacing(14)
        v.addWidget(self.heading("GEMINI AI", "AI video özeti", "Yerel video dosyanı veya desteklenen bir bağlantıyı özetle, ana fikirleri ve zaman damgalarını çıkar."))
        card=QFrame(); card.setObjectName("card"); cv=QVBoxLayout(card); cv.setContentsMargins(18,18,18,18); cv.setSpacing(11)
        self.summary_source=QLineEdit(); self.summary_source.setPlaceholderText("Video bağlantısı veya dosya yolu")
        sr=QHBoxLayout(); sr.addWidget(self.summary_source,1); sb=QPushButton("Dosya seç…"); sb.setObjectName("outlineButton"); sb.clicked.connect(self.choose_summary_file); sr.addWidget(sb); cv.addLayout(sr)
        self.summary_prompt=QLineEdit(); self.summary_prompt.setPlaceholderText("İsteğe bağlı: Özetin hangi konulara odaklansın?"); cv.addWidget(self.summary_prompt)
        note=QLabel("Gizlilik: Özetlenecek video Google Gemini’ye yüklenir. API anahtarı cihazında şifreli saklanır."); note.setObjectName("mutedSmall"); note.setWordWrap(True); cv.addWidget(note)
        v.addWidget(card)
        row=QHBoxLayout(); self.summary_status=QLabel("Gemini API anahtarı Ayarlar bölümünden eklenir."); self.summary_status.setObjectName("mutedSmall"); row.addWidget(self.summary_status,1)
        self.summary_btn=QPushButton("✧  Özeti oluştur"); self.summary_btn.setObjectName("primaryButton"); self.summary_btn.clicked.connect(self.start_summary); row.addWidget(self.summary_btn); v.addLayout(row)
        self.summary_output=QTextEdit(); self.summary_output.setReadOnly(True); self.summary_output.setPlaceholderText("Video özeti burada görünecek…"); self.summary_output.setObjectName("outputText"); v.addWidget(self.summary_output,1)
        save=QPushButton("Özeti Markdown olarak kaydet"); save.setObjectName("outlineButton"); save.clicked.connect(self.save_summary); v.addWidget(save,0,Qt.AlignmentFlag.AlignRight)
        return page

    def build_subtitle_page(self):
        page=QWidget(); v=QVBoxLayout(page); v.setContentsMargins(0,0,0,0); v.setSpacing(14)
        v.addWidget(self.heading("CİHAZDA ÇALIŞIR", "Otomatik altyazı", "Konuşmayı cihazında yazıya çevir; SRT ve VTT altyazılarını dışa aktar."))
        card=QFrame(); card.setObjectName("card"); cv=QVBoxLayout(card); cv.setContentsMargins(18,18,18,18); cv.setSpacing(12)
        row=QHBoxLayout(); self.subtitle_source=QLineEdit(); self.subtitle_source.setPlaceholderText("Video veya ses dosyasını seç"); row.addWidget(self.subtitle_source,1); pick=QPushButton("Dosya seç…"); pick.setObjectName("outlineButton"); pick.clicked.connect(self.choose_subtitle_file); row.addWidget(pick); cv.addLayout(row)
        opts=QHBoxLayout(); self.subtitle_language=QComboBox(); self.subtitle_language.addItems(["Otomatik", "Türkçe", "İngilizce", "Almanca", "Fransızca", "İspanyolca", "Arapça"]); self.subtitle_model=QComboBox(); self.subtitle_model.addItems(["base", "small", "medium"])
        opts.addWidget(QLabel("Dil")); opts.addWidget(self.subtitle_language); opts.addSpacing(10); opts.addWidget(QLabel("Model")); opts.addWidget(self.subtitle_model); opts.addStretch(); cv.addLayout(opts)
        self.subtitle_note=QLabel("Base konuşma modeli kurulumda gelir ve cihazında çalışır. Small/Medium modelleri ilk kullanımda internetten indirir."); self.subtitle_note.setObjectName("mutedSmall"); self.subtitle_note.setWordWrap(True); cv.addWidget(self.subtitle_note)
        v.addWidget(card)
        row=QHBoxLayout(); self.subtitle_status=QLabel("Altyazı oluşturulmaya hazır."); self.subtitle_status.setObjectName("mutedSmall"); row.addWidget(self.subtitle_status,1); self.subtitle_btn=QPushButton("▤  SRT + VTT oluştur"); self.subtitle_btn.setObjectName("primaryButton"); self.subtitle_btn.clicked.connect(self.start_subtitles); row.addWidget(self.subtitle_btn); v.addLayout(row)
        self.subtitle_output=QTextEdit(); self.subtitle_output.setReadOnly(True); self.subtitle_output.setPlaceholderText("Oluşan altyazıların konumu burada görünecek…"); self.subtitle_output.setObjectName("outputText"); v.addWidget(self.subtitle_output,1)
        return page

    def build_history(self):
        page=QWidget(); v=QVBoxLayout(page); v.setContentsMargins(0,0,0,0); v.addWidget(self.heading("KÜTÜPHANE", "İndirme geçmişi", "Tamamlanan ve başarısız işlemler bu bilgisayarda saklanır."))
        self.history_list=QListWidget(); self.history_list.setObjectName("recentList"); self.fill_history_list(self.history_list); v.addWidget(self.history_list,1)
        clear=QPushButton("Geçmişi temizle"); clear.setObjectName("outlineButton"); clear.clicked.connect(self.clear_history); v.addWidget(clear,0,Qt.AlignmentFlag.AlignRight); return page

    def build_settings(self):
        page=QWidget(); v=QVBoxLayout(page); v.setContentsMargins(0,0,0,0); v.addWidget(self.heading("UYGULAMA", "Ayarlar", "PIXORA bu bilgisayarda yerel çalışır; hesap veya profil gerekmez."))
        card=QFrame(); card.setObjectName("card"); cv=QVBoxLayout(card); cv.setContentsMargins(20,18,20,18); cv.setSpacing(10)
        title=QLabel("İndirme klasörü"); title.setObjectName("cardTitle"); cv.addWidget(title)
        path=QLabel(str(desktop_download_dir())); path.setObjectName("pathLabel"); path.setWordWrap(True); cv.addWidget(path)
        b=QPushButton("Klasörü aç"); b.setObjectName("outlineButton"); b.clicked.connect(lambda:os.startfile(str(desktop_download_dir()))); cv.addWidget(b,0,Qt.AlignmentFlag.AlignLeft)
        local=QLabel("İndirme ve dönüştürme işlemleri bu cihazda yapılır. Video özeti oluşturduğunda seçilen video Google Gemini API'ye gönderilir."); local.setObjectName("mutedSmall"); local.setWordWrap(True); cv.addWidget(local); v.addWidget(card)
        keycard=QFrame(); keycard.setObjectName("card"); kv=QVBoxLayout(keycard); kv.setContentsMargins(20,18,20,18); kv.setSpacing(10)
        keytitle=QLabel("Gemini API anahtarı"); keytitle.setObjectName("cardTitle"); kv.addWidget(keytitle)
        self.gemini_key_edit=QLineEdit(); self.gemini_key_edit.setEchoMode(QLineEdit.EchoMode.Password); self.gemini_key_edit.setPlaceholderText("Google AI Studio API anahtarını buraya yapıştır"); self.gemini_key_edit.setText(load_gemini_key()); kv.addWidget(self.gemini_key_edit)
        keyrow=QHBoxLayout(); self.key_status=QLabel("Anahtar Windows kullanıcı hesabıyla şifrelenerek saklanır."); self.key_status.setObjectName("mutedSmall"); keyrow.addWidget(self.key_status,1); keysave=QPushButton("Anahtarı kaydet"); keysave.setObjectName("primaryButton"); keysave.clicked.connect(self.save_key); keyrow.addWidget(keysave); kv.addLayout(keyrow)
        getkey=QLabel("Anahtar almak için Google AI Studio: aistudio.google.com/apikey"); getkey.setObjectName("mutedSmall"); kv.addWidget(getkey); v.addWidget(keycard)
        update_card=QFrame(); update_card.setObjectName("card"); uv=QVBoxLayout(update_card); uv.setContentsMargins(20,18,20,18); uv.setSpacing(10)
        update_title=QLabel("GitHub canlı güncelleme"); update_title.setObjectName("cardTitle"); uv.addWidget(update_title)
        update_note=QLabel(f"Kurulu sürüm: {APP_VERSION}. Herkese açık GitHub deposunun kararlı Releases sürümü kontrol edilir."); update_note.setObjectName("mutedSmall"); update_note.setWordWrap(True); uv.addWidget(update_note)
        self.update_repo_edit=QLineEdit(); self.update_repo_edit.setPlaceholderText("GitHub kullanıcı/depo  örn: Emrepromax/PIXORA"); self.update_repo_edit.setText(str(update_settings().get("github_repo", "Emrepromax/PIXORA"))); uv.addWidget(self.update_repo_edit)
        updaterow=QHBoxLayout(); self.update_save_btn=QPushButton("Depoyu kaydet"); self.update_save_btn.setObjectName("outlineButton"); self.update_save_btn.clicked.connect(self.save_update_settings); updaterow.addWidget(self.update_save_btn)
        self.update_check_btn=QPushButton("Güncellemeleri kontrol et"); self.update_check_btn.setObjectName("outlineButton"); self.update_check_btn.clicked.connect(self.check_updates); updaterow.addWidget(self.update_check_btn)
        self.update_install_btn=QPushButton("Güncellemeyi indir ve kur"); self.update_install_btn.setObjectName("primaryButton"); self.update_install_btn.setEnabled(False); self.update_install_btn.clicked.connect(self.download_update); updaterow.addWidget(self.update_install_btn); uv.addLayout(updaterow)
        self.update_status=QLabel("Henüz GitHub deposu ayarlanmamış."); self.update_status.setObjectName("mutedSmall"); self.update_status.setWordWrap(True); uv.addWidget(self.update_status)
        self.update_progress=QProgressBar(); self.update_progress.setRange(0,100); self.update_progress.setValue(0); self.update_progress.setVisible(False); uv.addWidget(self.update_progress)
        v.addWidget(update_card); v.addStretch()
        scroll=QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.Shape.NoFrame); scroll.setWidget(page); return scroll

    def save_update_settings(self):
        repo=self.update_repo_edit.text().strip().strip("/")
        if repo and not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",repo):
            QMessageBox.information(self,"GitHub deposu","Depo adını kullanıcı/depo biçiminde gir."); return
        data=update_settings(); data["github_repo"]=repo
        try:
            APP_DIR.mkdir(parents=True,exist_ok=True); SETTINGS_FILE.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
            self.update_status.setText("GitHub deposu kaydedildi." if repo else "Depo boş bırakıldı; canlı güncelleme kapalı.")
        except Exception as exc:
            QMessageBox.warning(self,"Ayar kaydedilemedi",str(exc))

    def auto_check_updates(self):
        repo=str(update_settings().get("github_repo","Emrepromax/PIXORA")).strip()
        if repo:
            self.update_repo_edit.setText(repo); self.check_updates(silent=True)

    def check_updates(self, checked=False, silent=False):
        repo=self.update_repo_edit.text().strip().strip("/")
        if not repo:
            self.update_status.setText("GitHub deposu girilmedi. Canlı güncelleme için herkese açık depo ve Release gerekli.")
            if not silent: QMessageBox.information(self,"GitHub deposu","Önce herkese açık PIXORA GitHub deponu kaydet.")
            return
        self._update_check_silent=silent; self.update_check_btn.setEnabled(False); self.update_install_btn.setEnabled(False)
        self.update_status.setText("GitHub Releases kontrol ediliyor...")
        self.update_worker=UpdateCheckWorker(repo,APP_VERSION); self.update_worker.checked.connect(self.on_updates_checked)
        self.update_worker.failed.connect(self.on_update_check_failed); self.update_worker.finished.connect(lambda:self.update_check_btn.setEnabled(True)); self.update_worker.start()

    def on_updates_checked(self, result):
        self.update_release=result
        if result["is_update"]:
            self.update_status.setText(f"PIXORA {result['latest_version']} bulundu. Kurulu sürüm: {APP_VERSION}.")
            self.update_install_btn.setEnabled(True)
            if not self._update_check_silent:
                QMessageBox.information(self,"Güncelleme bulundu",f"PIXORA {result['latest_version']} sürümü hazır. Güncellemeyi indirip kurabilirsin.")
        else:
            self.update_status.setText(f"PIXORA güncel. Son sürüm: {result['latest_version']}.")

    def on_update_check_failed(self, message):
        self.update_status.setText(f"Güncelleme kontrol edilemedi: {message}")
        if not self._update_check_silent: QMessageBox.warning(self,"Güncelleme kontrolü",message)

    def download_update(self):
        asset=(self.update_release or {}).get("asset")
        if not asset: return
        self.update_install_btn.setEnabled(False); self.update_check_btn.setEnabled(False); self.update_progress.setVisible(True); self.update_progress.setValue(0)
        self.update_status.setText("GitHub installer'ı indiriliyor...")
        destination=APP_DIR/"updates"
        self.update_download_worker=UpdateDownloadWorker(asset,str(destination)); self.update_download_worker.progress.connect(self.update_progress.setValue)
        self.update_download_worker.completed.connect(self.on_update_downloaded); self.update_download_worker.failed.connect(self.on_update_download_failed)
        self.update_download_worker.finished.connect(lambda:self.update_check_btn.setEnabled(True)); self.update_download_worker.start()

    def on_update_downloaded(self, installer):
        answer=QMessageBox.question(self,"Güncelleme hazır",f"PIXORA {self.update_release['latest_version']} indirildi. Kurulum başlayacak ve PIXORA kapanacak. Devam edilsin mi?",QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
        if answer!=QMessageBox.StandardButton.Yes:
            self.update_status.setText(f"Installer indirildi: {installer}"); self.update_install_btn.setEnabled(True); return
        try:
            subprocess.Popen([installer,"/SILENT","/CLOSEAPPLICATIONS","/NORESTART"],cwd=str(Path(installer).parent),close_fds=True)
            self.update_status.setText("Güncelleyici başlatıldı. PIXORA kapanıyor...")
            QTimer.singleShot(900,QApplication.quit)
        except Exception as exc:
            self.update_status.setText(f"Installer açılamadı: {exc}"); self.update_install_btn.setEnabled(True)

    def on_update_download_failed(self, message):
        self.update_status.setText(f"Güncelleme indirilemedi: {message}"); self.update_install_btn.setEnabled(bool(self.update_release and self.update_release.get("is_update")))

    def simple_page(self, eyebrow, title, subtitle, body):
        page=QWidget(); v=QVBoxLayout(page); v.setContentsMargins(0,0,0,0); v.addWidget(self.heading(eyebrow,title,subtitle)); card=QFrame(); card.setObjectName("card"); c=QVBoxLayout(card); c.setContentsMargins(24,24,24,24); label=QLabel(body); label.setObjectName("mutedSmall"); label.setWordWrap(True); c.addWidget(label); v.addWidget(card); v.addStretch(); return page

    def heading(self, eyebrow, title, subtitle):
        w=QWidget(); v=QVBoxLayout(w); v.setContentsMargins(0,3,0,1); v.setSpacing(5); e=QLabel(eyebrow); e.setObjectName("eyebrow"); t=QLabel(title); t.setObjectName("pageTitle"); s=QLabel(subtitle); s.setObjectName("muted"); v.addWidget(e); v.addWidget(t); v.addWidget(s); return w

    def build_metric_card(self, icon, title, value):
        card=QFrame(); card.setObjectName("metricCard"); h=QHBoxLayout(card); h.setContentsMargins(14,13,14,13); ico=QLabel(icon); ico.setObjectName("metricIcon"); ico.setFixedSize(37,37); ico.setAlignment(Qt.AlignmentFlag.AlignCenter); box=QVBoxLayout(); a=QLabel(title); a.setObjectName("mutedSmall"); b=QLabel(value); b.setObjectName("metricValue"); box.addWidget(a); box.addWidget(b); h.addWidget(ico); h.addLayout(box); h.addStretch(); return card

    def show_page(self, index):
        self.pages.setCurrentIndex(index)
        self.breadcrumb.setText("PIXORA   /   " + ["Genel Bakış", "Medya İndirici", "Dönüştürücü", "AI Video Özeti", "AI Altyazı", "İndirme Geçmişi", "Ayarlar"][index])
        self.nav_buttons[index].setChecked(True)
        effect=QGraphicsOpacityEffect(self.pages.currentWidget()); self.pages.currentWidget().setGraphicsEffect(effect)
        anim=QPropertyAnimation(effect,b"opacity",self); anim.setDuration(160); anim.setStartValue(.45); anim.setEndValue(1); anim.setEasingCurve(QEasingCurve.Type.OutCubic); anim.start(); self._page_anim=anim

    def paste_url(self, field=None):
        text=QApplication.clipboard().text().strip()
        field=field or self.url_edit
        if text:
            for entry in getattr(self, "url_inputs", [field]): entry.setText(text)
            self.show_page(1)
        elif hasattr(self,"info_label"): self.info_label.setText("Panoda bağlantı bulunamadı.")

    def analyze_url(self, field=None):
        url=(field or self.url_edit).text().strip()
        if not url:
            QMessageBox.information(self,"Bağlantı gerekli","Önce medya bağlantısını yapıştır."); return
        self.url_edit.setText(url)
        self.show_page(1); self.analyze_btn.setEnabled(False); self.info_label.setText("Bağlantı analiz ediliyor…")
        self.worker=MediaWorker(url,"analyze"); self.worker.analyzed.connect(self.on_analyzed); self.worker.failed.connect(self.on_failed); self.worker.finished.connect(lambda:self.analyze_btn.setEnabled(True)); self.worker.start()

    def on_analyzed(self, info):
        self.media_info=info; self.media_title.setText(info["title"]); dur=info.get("duration"); duration=f" · {int(dur)//60}:{int(dur)%60:02d}" if dur else ""
        self.media_sub.setText(f"{info.get('extractor','Kaynak')} · {info.get('formats',0)} kalite seçeneği{duration}")
        self.info_label.setText("Bağlantı hazır. İndirme türünü ve kaliteyi seçebilirsin.")
        self.progress_text.setText("İndirmeye hazır"); self.status_label.findChild(QLabel,"metricValue").setText("Bağlantı hazır")

    def start_download(self):
        url=self.url_edit.text().strip()
        if not url:
            QMessageBox.information(self,"Bağlantı gerekli","İndirmek için önce bir bağlantı yapıştır."); return
        kind="audio" if self.kind_combo.currentText()=="Ses" else "video"
        q=self.quality_combo.currentText()
        if q=="En yüksek": q="2160p"
        fmt=self.format_combo.currentText()
        if kind=="audio" and fmt not in ("MP3", "M4A"):
            fmt="M4A"
        self.download_btn.setEnabled(False); self.progress_bar.setValue(0); self.percent_label.setText("0%"); self.progress_text.setText("İndirme hazırlanıyor…")
        self.worker=MediaWorker(url,"download",kind,q,fmt,self.dest_label.text()); self.worker.progress.connect(self.on_progress); self.worker.stage.connect(self.progress_text.setText); self.worker.completed.connect(self.on_completed); self.worker.failed.connect(self.on_failed); self.worker.finished.connect(lambda:self.download_btn.setEnabled(True)); self.worker.start()

    def update_format_options(self):
        current=self.format_combo.currentText()
        self.format_combo.blockSignals(True)
        self.format_combo.clear()
        if self.kind_combo.currentText()=="Ses":
            self.format_combo.addItems(["MP3", "M4A", "WAV", "FLAC"])
        else:
            self.format_combo.addItems(["MP4", "MKV", "WebM"])
        index=self.format_combo.findText(current)
        if index>=0: self.format_combo.setCurrentIndex(index)
        self.format_combo.blockSignals(False)

    def on_progress(self, info):
        self.progress_bar.setValue(info["percent"]); self.percent_label.setText(f"{info['percent']}%")
        speed=info.get("speed"); eta=info.get("eta"); status="İndiriliyor"
        if speed: status+=f" · {speed/1024/1024:.1f} MB/sn"
        if eta: status+=f" · yaklaşık {int(eta)} sn kaldı"
        self.progress_text.setText(status)

    def on_completed(self, info):
        self.progress_bar.setValue(100); self.percent_label.setText("100%"); self.progress_text.setText("İndirme tamamlandı")
        self.add_history({"title":info["title"],"path":info["path"],"date":datetime.now().strftime("%d.%m.%Y %H:%M"),"status":"Tamamlandı"})
        self.total_label.findChild(QLabel,"metricValue").setText(str(len(self.history_data())))
        self.fill_history_list(self.recent_list,5)
        QMessageBox.information(self,"İndirme tamamlandı",f"Dosya kaydedildi:\n{info['path']}")

    def on_failed(self, message):
        self.progress_text.setText("İşlem tamamlanamadı"); self.info_label.setText(message[:250]); QMessageBox.warning(self,"PIXORA",message[:1200])

    def choose_folder(self):
        path=QFileDialog.getExistingDirectory(self,"İndirme klasörü seç",str(desktop_download_dir()))
        if path: self.dest_label.setText(path)

    def choose_convert_source(self):
        path,_=QFileDialog.getOpenFileName(self,"Dönüştürülecek medyayı seç",str(Path.home()),"Medya dosyaları (*.mp4 *.mkv *.mov *.webm *.avi *.mp3 *.m4a *.wav *.flac *.aac *.ogg *.opus);;Tüm dosyalar (*.*)")
        if path: self.convert_source.setText(path)

    def start_convert(self):
        source=self.convert_source.text().strip()
        if not Path(source).is_file():
            QMessageBox.information(self,"Dosya seç","Önce dönüştürülecek video veya ses dosyasını seç."); return
        ext=self.convert_format.currentText().lower()
        target=Path(source).with_name(Path(source).stem+"_PIXORA."+ext)
        n=2
        while target.exists():
            target=Path(source).with_name(f"{Path(source).stem}_PIXORA_{n}.{ext}"); n+=1
        self.convert_btn.setEnabled(False); self.convert_progress.setValue(0); self.convert_status.setText("Dönüştürme başlıyor…")
        self.convert_worker=ConverterWorker(source,str(target),self.convert_quality.currentText(),self.convert_bitrate.currentText())
        self.convert_worker.progress.connect(lambda pct,msg:(self.convert_progress.setValue(pct),self.convert_status.setText(msg)))
        self.convert_worker.completed.connect(self.on_convert_done); self.convert_worker.failed.connect(self.on_convert_error)
        self.convert_worker.finished.connect(lambda:self.convert_btn.setEnabled(True)); self.convert_worker.start()

    def on_convert_done(self, path):
        self.convert_progress.setValue(100); self.convert_status.setText("Dönüştürme tamamlandı.")
        self.add_history({"title":Path(path).name,"path":path,"date":datetime.now().strftime("%d.%m.%Y %H:%M"),"status":"Dönüştürüldü"})
        QMessageBox.information(self,"Dönüştürme tamamlandı",f"Dosya kaydedildi:\n{path}")

    def on_convert_error(self, message):
        self.convert_status.setText("Dönüştürme tamamlanamadı."); QMessageBox.warning(self,"Dönüştürücü",message[:1500])

    def choose_summary_file(self):
        path,_=QFileDialog.getOpenFileName(self,"Özetlenecek videoyu seç",str(Path.home()),"Video ve ses (*.mp4 *.mkv *.mov *.webm *.avi *.mp3 *.m4a *.wav *.flac);;Tüm dosyalar (*.*)")
        if path: self.summary_source.setText(path)

    def start_summary(self):
        source=self.summary_source.text().strip()
        if not source:
            QMessageBox.information(self,"Video gerekli","Video bağlantısı yapıştır veya bir video dosyası seç."); return
        key=load_gemini_key()
        if not key:
            self.show_page(6); QMessageBox.information(self,"Gemini API anahtarı","Özet oluşturmak için Ayarlar bölümüne Gemini API anahtarını ekle."); return
        self.summary_btn.setEnabled(False); self.summary_status.setText("Özet hazırlanıyor…")
        self.summary_worker=SummaryWorker(source,key,self.summary_prompt.text())
        self.summary_worker.progress.connect(self.summary_status.setText); self.summary_worker.completed.connect(self.on_summary_done)
        self.summary_worker.failed.connect(self.on_summary_error); self.summary_worker.finished.connect(lambda:self.summary_btn.setEnabled(True)); self.summary_worker.start()

    def on_summary_done(self, text):
        self.summary_output.setPlainText(text); self.summary_status.setText("Özet hazır.")

    def on_summary_error(self, message):
        self.summary_status.setText("Özet oluşturulamadı."); QMessageBox.warning(self,"AI video özeti",message[:1800])

    def save_summary(self):
        text=self.summary_output.toPlainText().strip()
        if not text:
            QMessageBox.information(self,"Özet yok","Önce bir video özeti oluştur."); return
        path,_=QFileDialog.getSaveFileName(self,"Özeti kaydet",str(desktop_download_dir()/"PIXORA_video_ozeti.md"),"Markdown (*.md);;Metin dosyası (*.txt)")
        if path:
            Path(path).write_text(text,encoding="utf-8"); self.summary_status.setText(f"Kaydedildi: {path}")

    def choose_subtitle_file(self):
        path,_=QFileDialog.getOpenFileName(self,"Altyazısı oluşturulacak medya dosyasını seç",str(Path.home()),"Medya dosyaları (*.mp4 *.mkv *.mov *.webm *.avi *.mp3 *.m4a *.wav *.flac *.aac);;Tüm dosyalar (*.*)")
        if path: self.subtitle_source.setText(path)

    def start_subtitles(self):
        source=self.subtitle_source.text().strip()
        if not Path(source).is_file():
            QMessageBox.information(self,"Dosya seç","Önce video veya ses dosyası seç."); return
        self.subtitle_btn.setEnabled(False); self.subtitle_status.setText("Altyazı hazırlanıyor…"); self.subtitle_output.clear()
        self.subtitle_worker=SubtitleWorker(source,self.subtitle_language.currentText(),self.subtitle_model.currentText())
        self.subtitle_worker.progress.connect(self.subtitle_status.setText); self.subtitle_worker.completed.connect(self.on_subtitles_done)
        self.subtitle_worker.failed.connect(self.on_subtitles_error); self.subtitle_worker.finished.connect(lambda:self.subtitle_btn.setEnabled(True)); self.subtitle_worker.start()

    def on_subtitles_done(self, paths):
        self.subtitle_output.setPlainText(paths); self.subtitle_status.setText("SRT ve VTT altyazıları oluşturuldu.")
        self.add_history({"title":Path(paths.splitlines()[0]).name,"path":paths,"date":datetime.now().strftime("%d.%m.%Y %H:%M"),"status":"Altyazı oluşturuldu"})

    def on_subtitles_error(self, message):
        self.subtitle_status.setText("Altyazı oluşturulamadı."); QMessageBox.warning(self,"AI altyazı",message[:1600])

    def save_key(self):
        key=self.gemini_key_edit.text().strip()
        if not key:
            QMessageBox.information(self,"API anahtarı gerekli","Google AI Studio API anahtarını yapıştır."); return
        try:
            save_gemini_key(key); self.key_status.setText("Anahtar cihazında şifreli kaydedildi."); self.summary_status.setText("Gemini anahtarı hazır.")
            QMessageBox.information(self,"PIXORA","Gemini API anahtarı güvenli biçimde kaydedildi.")
        except Exception as exc:
            QMessageBox.warning(self,"Anahtar kaydedilemedi",str(exc))

    def show_sites(self):
        try:
            from yt_dlp.extractor import gen_extractor_classes
            sites=sorted({c.IE_NAME.replace("-", " ").title() for c in gen_extractor_classes() if getattr(c,"IE_NAME",None) and not c.IE_NAME.startswith("generic")})
            sample=", ".join(sites[:80])
            QMessageBox.information(self,"Desteklenen kaynaklar",f"PIXORA, yt-dlp'nin desteklediği kaynakları kullanır. Site desteği zaman içinde değişebilir.\n\nÖrnek kaynaklar:\n{sample}\n\nBazı bağlantılar giriş, bölge veya kaynağın kısıtlamalarına bağlı olarak çalışmayabilir.")
        except Exception: QMessageBox.information(self,"Desteklenen kaynaklar","YouTube, TikTok, Instagram, Facebook ve yt-dlp'nin desteklediği diğer kaynaklar.")

    def history_data(self):
        try: return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except Exception: return []

    def add_history(self, item):
        data=self.history_data(); data.insert(0,item); HISTORY_FILE.write_text(json.dumps(data[:200],ensure_ascii=False,indent=2),encoding="utf-8")
        self.fill_history_list(self.history_list)

    def fill_history_list(self, widget, limit=None):
        if widget is None: return
        widget.clear()
        for item in self.history_data()[:limit]:
            title=item.get("title","Medya"); date=item.get("date",""); status=item.get("status",""); path=item.get("path","")
            row=QListWidgetItem(f"  ▣   {title}\n       {date}   ·   {status}\n       {path}"); widget.addItem(row)
        if widget.count()==0: widget.addItem("  Henüz indirme yok. Bir bağlantı yapıştırarak başlayabilirsin.")

    def clear_history(self):
        if QMessageBox.question(self,"Geçmişi temizle","İndirme geçmişi silinsin mi?")==QMessageBox.StandardButton.Yes:
            HISTORY_FILE.write_text("[]",encoding="utf-8"); self.fill_history_list(self.history_list); self.fill_history_list(self.recent_list,5)


STYLE = """
* { font-family: 'Segoe UI', 'Arial'; color:#edf0f7; font-size:13px; }
QMainWindow { background:#0b0e13; }
#sidebar { background:#0c0f15; border-right:1px solid #252b36; }
#logoMark { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #ad91ff,stop:1 #64ddd3); color:#11141b; font-size:19px; font-weight:900; border-radius:10px; min-width:32px; max-width:32px; min-height:32px; max-height:32px; qproperty-alignment:AlignCenter; }
#brand { font-size:20px; font-weight:800; letter-spacing:2px; }
#navCaption { color:#70798a; font-size:10px; font-weight:700; letter-spacing:1.5px; padding:7px 8px; }
#navButton { background:transparent; border:0; border-radius:9px; color:#9aa2b1; text-align:left; padding:11px 12px; font-size:13px; }
#navButton:hover { background:#171b25; color:#fff; }
#navButton:checked { background:#1b1a29; color:#d5caff; border-left:2px solid #a68bff; }
#localCard { background:#151923; border:1px solid #282e3b; border-radius:11px; }
#localTitle { color:#8be0bd; font-weight:700; font-size:12px; }
#contentArea { background:qradialgradient(cx:0.8,cy:0,xr:0.55,yr:0.5,stop:0 #16132a,stop:1 #0b0e13); }
#breadcrumb { color:#9da5b3; font-size:12px; }
#outlineButton,#iconButton { background:#151a23; border:1px solid #2a3140; border-radius:8px; color:#d8dce5; padding:9px 12px; }
#outlineButton:hover,#iconButton:hover { border-color:#8e73df; background:#1b1b2a; }
#iconButton { min-width:38px; max-width:38px; }
#eyebrow { color:#b19aff; font-size:10px; font-weight:800; letter-spacing:2px; }
#pageTitle { font-size:28px; font-weight:800; color:#f2f3f7; }
#muted { color:#9aa2b1; font-size:13px; }
#mutedSmall { color:#8992a2; font-size:11px; }
#heroCard { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #1d1a2c,stop:0.65 #161a24,stop:1 #142726); border:1px solid #37324b; border-radius:14px; }
#card,#metricCard { background:#11151d; border:1px solid #252c38; border-radius:12px; }
#cardTitle { font-size:15px; font-weight:700; color:#f0f2f7; }
QLineEdit,QComboBox { background:#0d1118; border:1px solid #303746; border-radius:8px; padding:10px 11px; color:#f0f2f7; selection-background-color:#725bd1; }
QLineEdit:focus,QComboBox:focus { border:1px solid #977df0; }
QComboBox::drop-down { border:0; width:25px; }
QComboBox QAbstractItemView { background:#171c26; border:1px solid #303746; selection-background-color:#393055; }
#primaryButton { background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #9274ed,stop:1 #7d67d4); color:white; border:0; border-radius:8px; padding:10px 15px; font-weight:700; }
#primaryButton:hover { background:#a18afa; }
#primaryButton:disabled { background:#413958; color:#9991aa; }
#metricIcon { background:#242036; color:#c2acff; border-radius:9px; font-size:17px; }
#metricValue { color:#f1f3f8; font-size:16px; font-weight:700; }
#sectionTitle { font-size:15px; font-weight:700; }
#textButton { background:transparent; border:0; color:#b5a2ff; }
#recentList { background:#11151d; border:1px solid #252c38; border-radius:11px; padding:6px; }
#recentList::item { min-height:58px; border-bottom:1px solid #242a35; padding:6px; color:#d9deea; }
#recentList::item:selected { background:#211e31; }
#outputText { background:#0d1118; border:1px solid #2b3240; border-radius:10px; padding:12px; color:#e4e8f1; selection-background-color:#725bd1; }
#pathLabel { color:#c4c9d5; font-size:11px; }
#accentText { color:#b5a2ff; font-weight:700; }
QProgressBar { background:#252b37; border:0; border-radius:3px; }
QProgressBar::chunk { background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #a285ff,stop:1 #69ddd2); border-radius:3px; }
QScrollBar:vertical { background:#0e1219; width:9px; margin:0; }
QScrollBar::handle:vertical { background:#363d4b; border-radius:4px; min-height:24px; }
QMessageBox { background:#141923; }
"""


def main():
    app=QApplication(sys.argv); app.setApplicationName(APP_NAME); app.setApplicationVersion(APP_VERSION)
    app.setFont(QFont("Segoe UI",10)); win=PixoraWindow(); win.show(); sys.exit(app.exec())


if __name__=="__main__": main()
