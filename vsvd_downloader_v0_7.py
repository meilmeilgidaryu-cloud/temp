import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext
import threading
import os
import json
import subprocess
import sys
import shutil
import platform
import webbrowser
import hashlib
import zipfile
import uuid
import urllib.request
import tempfile
import re
import shlex
from datetime import datetime

# Pillow / yt-dlp / gallery-dl — 로컬 packages 경로 설정 후 import
Image = None
ImageTk = None
PIL_AVAILABLE = False
YoutubeDL = None
# yt-dlp 의 ignoreerrors 옵션에도 삼켜지지 않는 취소 예외 (yt-dlp import 시 생성)
YtdlpCancelled = None

# 앱(exe/py) 폴더 기준 로컬 패키지 디렉터리 이름
LOCAL_PACKAGES_DIRNAME = "packages"


def get_app_dir() -> str:
    """실행 중인 exe 또는 .py 파일이 있는 폴더."""
    try:
        if globals().get("__compiled__") or getattr(sys, "frozen", False):
            return os.path.dirname(os.path.abspath(sys.executable))
        return os.path.dirname(os.path.abspath(__file__))
    except Exception:
        try:
            return os.path.dirname(os.path.abspath(sys.argv[0]))
        except Exception:
            return os.getcwd()


def get_local_packages_dir() -> str:
    """의존성 설치 위치: (exe|py 폴더)/packages"""
    return os.path.join(get_app_dir(), LOCAL_PACKAGES_DIRNAME)


def ensure_local_packages_path():
    """로컬 packages 를 sys.path 맨 앞에 넣어 import 가능하게 함."""
    pkg = get_local_packages_dir()
    try:
        os.makedirs(pkg, exist_ok=True)
    except Exception:
        pass
    if pkg and os.path.isdir(pkg):
        while pkg in sys.path:
            sys.path.remove(pkg)
        sys.path.insert(0, pkg)
    return pkg


def try_import_pillow() -> bool:
    """로컬 packages 우선으로 Pillow import."""
    global Image, ImageTk, PIL_AVAILABLE
    ensure_local_packages_path()
    try:
        import importlib
        importlib.invalidate_caches()
        for name in list(sys.modules):
            if name == "PIL" or name.startswith("PIL."):
                del sys.modules[name]
        from PIL import Image as _Image, ImageTk as _ImageTk
        Image = _Image
        ImageTk = _ImageTk
        PIL_AVAILABLE = True
        return True
    except Exception:
        Image = None
        ImageTk = None
        PIL_AVAILABLE = False
        return False


def try_import_ytdlp():
    global YoutubeDL, YtdlpCancelled
    ensure_local_packages_path()
    try:
        import importlib
        importlib.invalidate_caches()
        for name in list(sys.modules):
            if name == "yt_dlp" or name.startswith("yt_dlp."):
                del sys.modules[name]
        from yt_dlp import YoutubeDL as YDL
        YoutubeDL = YDL
        try:
            from yt_dlp.utils import DownloadCancelled as _YtCancelled
            YtdlpCancelled = type("YtdlpDownloadCancelled", (DownloadCancelled, _YtCancelled), {})
        except Exception:
            YtdlpCancelled = None
        return True
    except Exception:
        YoutubeDL = None
        return False


# yt-dlp 의 YouTube 처리에 필요한 JavaScript 런타임
DENO_MIN_VERSION = (2, 3, 0)


def get_deno_dir() -> str:
    """packages/ 와 분리 — pip --target 업데이트는 bin 폴더를 통째로 교체함."""
    return os.path.join(get_app_dir(), "tools", "deno")


def deno_exe_name() -> str:
    return "deno.exe" if sys.platform == "win32" else "deno"


def ensure_deno_path():
    """앱 폴더에 설치한 Deno 를 PATH 맨 앞에 등록 (yt-dlp 와 자식 프로세스가 찾을 수 있게)."""
    folder = get_deno_dir()
    if not os.path.isfile(os.path.join(folder, deno_exe_name())):
        return
    paths = os.environ.get("PATH", "").split(os.pathsep)
    if folder not in paths:
        os.environ["PATH"] = os.pathsep.join([folder] + paths)


def read_deno_version(exe: str = None):
    """(major, minor, patch). 없거나 실행할 수 없으면 None."""
    exe = exe or shutil.which("deno")
    if not exe:
        return None
    try:
        result = subprocess.run(
            [exe, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"^deno (\d+)\.(\d+)\.(\d+)", result.stdout or "")
    if result.returncode != 0 or not match:
        return None
    return tuple(int(x) for x in match.groups())


def check_gallery_dl() -> bool:
    """gallery-dl 사용 가능 여부 (로컬 packages 모듈 또는 PATH CLI)."""
    ensure_local_packages_path()
    try:
        import importlib
        importlib.invalidate_caches()
        for name in list(sys.modules):
            if name == "gallery_dl" or name.startswith("gallery_dl."):
                del sys.modules[name]
        import gallery_dl  # noqa: F401
        return True
    except Exception:
        pass
    return shutil.which("gallery-dl") is not None


# 모듈 로드 시점에 로컬 packages 경로 등록 후 Pillow 1차 시도
try:
    ensure_local_packages_path()
    try_import_pillow()
except Exception:
    pass




def format_filesize(size):
    if size is None:
        return "?"
    try:
        size = float(size)
    except (TypeError, ValueError):
        return "?"
    for unit in ["B", "KB", "MB", "GB"]:
        if size < 1024:
            return f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}TB"


def make_unique_path(filepath: str) -> str:
    """같은 이름 파일이 있으면 '이름 (1).ext', '이름 (2).ext' 형태로 변경"""
    if not filepath or not os.path.exists(filepath):
        return filepath
    root, ext = os.path.splitext(filepath)
    n = 1
    while True:
        candidate = f"{root} ({n}){ext}"
        if not os.path.exists(candidate):
            return candidate
        n += 1


class DownloadCancelled(Exception):
    """사용자가 다운로드를 취소했을 때 발생하는 예외"""
    pass


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text) -> str:
    return _ANSI_RE.sub("", str(text or ""))


def safe_folder_name(name) -> str:
    """플레이리스트 제목 → 안전한 폴더 이름 ('..', 예약어, 끝의 점/공백 방지)."""
    cleaned = "".join(c for c in str(name or "") if c not in '\\/:*?"<>|' and ord(c) >= 32)
    cleaned = cleaned.strip(" .")[:120].rstrip(" .")
    reserved = {"CON", "PRN", "AUX", "NUL"}
    reserved.update(f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10))
    if cleaned.split(".")[0].upper() in reserved:
        cleaned = "_" + cleaned
    return cleaned or "playlist"


def escape_outtmpl(path: str) -> str:
    """경로/제목의 '%' 가 yt-dlp 출력 템플릿으로 해석되지 않게 함."""
    return path.replace("%", "%%")


def atomic_write_json(path: str, data):
    """임시 파일에 쓴 뒤 교체 — 저장 중 종료/동시 저장에도 파일이 깨지지 않음."""
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def backup_corrupt_file(path: str):
    """읽을 수 없는 데이터 파일은 덮어쓰기 전에 따로 보관."""
    try:
        if os.path.isfile(path):
            shutil.copy2(path, f"{path}.corrupt-{datetime.now():%Y%m%d_%H%M%S}")
    except OSError:
        pass


def split_command(text: str) -> list:
    """따옴표로 묶은 공백 경로를 보존해 명령을 분리."""
    text = (text or "").strip()
    if sys.platform == "win32":
        if text.count('"') % 2:
            raise ValueError("따옴표가 닫히지 않았습니다.")
        return [p.replace('"', "") for p in re.findall(r'(?:[^\s"]|"[^"]*")+', text)]
    return shlex.split(text)


def join_command(parts) -> str:
    parts = [str(p) for p in parts]
    if sys.platform == "win32":
        return subprocess.list2cmdline(parts)
    return " ".join(shlex.quote(p) if re.search(r"""[\s"'\\]""", p) else p for p in parts)


def wheel_units(event) -> int:
    """OS 별 마우스 휠 이벤트 → 스크롤 단위."""
    num = getattr(event, "num", None)
    if num == 4:
        return -1
    if num == 5:
        return 1
    delta = getattr(event, "delta", 0) or 0
    if not delta:
        return 0
    if abs(delta) >= 120:
        return int(-delta / 120)
    return -1 if delta > 0 else 1


def chrome_beta_user_data_dir() -> str:
    """yt-dlp 는 'chrome beta' 를 모르므로 프로필 경로를 직접 지정."""
    if sys.platform == "win32":
        return os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome Beta", "User Data")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/Google/Chrome Beta")
    return os.path.expanduser("~/.config/google-chrome-beta")


APP_VERSION = "0.7"
HISTORY_LIMIT = 500

DEFAULT_INSTALL_CMDS = {
    # 실제 설치는 _run_pip_install 이 --target=(앱폴더)/packages 로 수행
    "ytdlp": ["{python}", "-m", "pip", "install", "-U", "--target", "{packages}", "yt-dlp[default]"],
    "gallerydl": ["{python}", "-m", "pip", "install", "-U", "--target", "{packages}", "gallery-dl"],
    "pillow": ["{python}", "-m", "pip", "install", "-U", "--target", "{packages}", "Pillow"],
    "ffmpeg_win": ["winget", "install", "--id=Gyan.FFmpeg", "-e", "--accept-package-agreements", "--accept-source-agreements"],
}

# 실행 명령 (다운로드 시). {url} {outdir} {python} {packages} 자리표시자
DEFAULT_RUN_CMDS = {
    "gallerydl": ["{python}", "-m", "gallery_dl", "-d", "{outdir}", "{url}"],
}

INSTALL_REFS = {
    "ytdlp": "https://github.com/yt-dlp/yt-dlp  |  pip: yt-dlp",
    "gallerydl": "https://github.com/mikf/gallery-dl  |  pip: gallery-dl",
    "pillow": "https://python-pillow.org  |  pip: Pillow",
    "ffmpeg_win": "https://www.gyan.dev/ffmpeg/builds/  |  winget: Gyan.FFmpeg",
}

# 간단한 UI 문자열 (ko / en)
I18N = {
    "ko": {
        "subtitle": "Very Simple Video Downloader",
        "deps": "필수 프로그램 상태",
        "tab_dl": "  다운로드  ",
        "tab_queue": "  대기열  ",
        "tab_hist": "  다운로드 기록  ",
        "tab_help": "  도움말 / 설치 안내  ",
        "tab_adv": "  고급 옵션  ",
        "url": "영상 URL (YouTube 등):",
        "paste": "지우기 + 붙여넣기",
        "paste2": "클립보드 붙여넣기",
        "folder": "저장 폴더:",
        "folder_btn": "폴더 변경",
        "speed": "다운로드 속도 제한:",
        "speed_hint": "KB/s  (무제한 또는 숫자 직접 입력 가능)",
        "unlimited": "무제한",
        "single": "단일 영상만 다운로드 (체크 해제 시 플레이리스트 전체 다운로드 활성화)",
        "hint_single": "※ 현재: 단일 영상 모드 — 플레이리스트 URL이어도 첫 영상만 처리합니다.",
        "hint_playlist": "※ 현재: 플레이리스트 모드 — 전체 영상을 받고, 폴더 생성 옵션을 사용할 수 있습니다.",
        "btn_ytdlp": "yt-dlp 포맷 선택 후 다운로드",
        "btn_gdl": "gallery-dl 다운로드",
        "btn_cancel": "다운로드 취소",
        "btn_info": "정보만 보기",
        "log": "로그:",
        "lang": "언어",
        "advanced": "고급 옵션",
        "ready": "준비됨",
        "progress": "다운로드 진행",
        "progress_idle": "대기 중",
        "percent": "진행률",
        "dl_speed": "속도",
        "eta": "남은 시간",
        "queue_title": "다운로드 대기열 (순차/동시 처리)",
        "concurrent": "동시 다운로드 수:",
        "queue_hint": "포맷 선택 후 대기열에 추가됩니다. 완료 시 팝업 없이 상태만 표시됩니다.",
        "hist_hint": "더블클릭 또는 [포맷 선택 후 다운로드] 버튼으로 다시 받을 수 있습니다.",
        "fmt_hint": "원하는 항목을 선택한 뒤 [다운로드]를 누르세요. 목록에서 더블클릭해도 다운로드가 시작됩니다.",
        "fmt_title": "화질 / 포맷 선택 - VSVD",
        "lang_changed": "언어가 한국어로 변경되었습니다.",
        "install_ytdlp": "yt-dlp 설치/업데이트",
        "install_deno": "Deno 설치/업데이트",
        "install_gdl": "gallery-dl 설치/업데이트",
        "install_pillow": "Pillow 설치/업데이트",
        "install_ffmpeg": "ffmpeg 설치 도우미",
        "recheck": "상태 다시 확인",
        "status_col": "상태",
        "title_col": "제목",
        "format_col": "포맷",
        "added_col": "추가 시각",
        "started_col": "시작 시각",
        "finished_col": "완료 시각",
        "thumb_col": "썸네일",
        "preview_ph": "미리보기",
        "date_col": "날짜",
        "url_col": "URL",
        "channel_col": "채널",
        "btn_clear_done": "완료 정리",
        "btn_clear_fail": "실패 정리",
        "btn_cancel_sel": "선택 취소",
        "btn_resume_sel": "선택 재개",
        "btn_pause_sel": "선택 일시정지",
        "btn_remove_sel": "선택 제거",
        "completed_msg": "다운로드 완료",
        "save_path": "저장 경로:",
        "dl_scope": "다운로드 범위:",
        "scope_single": "단일 영상만",
        "scope_batch": "플레이리스트/채널 일괄",
        "opts_frame": "다운로드 옵션",
        "folder_change": "폴더 변경",

        "login_frame": "YouTube 로그인 (쿠키) — 봇검사·연령제한",
        "login_hint": "연령제한·봇 검사가 있는 영상은 로그인한 브라우저 쿠키가 필요합니다. 브라우저를 완전히 종료한 뒤 선택하세요.",
        "browser_cookies": "브라우저 쿠키:",
        "cookie_file": "쿠키 파일:",
        "cookie_browse": "파일 선택",
        "login_reset": "로그인 초기화",
        "cookie_note": "※ 쿠키는 이 PC 설정에만 저장되며 외부로 전송되지 않습니다. 쿠키 파일이 있으면 파일 우선, 없으면 브라우저 쿠키를 사용합니다.",
        "help_title": "VSVD 사용 안내",
        "help_intro": "이 앱은 yt-dlp와 ffmpeg를 사용합니다.\n처음 사용하기 전에 아래 프로그램이 필요합니다.",
        "help_login_title": "YouTube 로그인 (쿠키) — 봇 검사 / 연령제한",
        "help_login_body": "• YouTube 봇 검사나 연령제한 영상을 받으려면 로그인 쿠키가 필요합니다.\n• 비밀번호를 앱에 입력하지 않습니다. 브라우저에 이미 로그인된 세션(쿠키)만 사용합니다.\n\n【방법 1】 브라우저 쿠키 (권장)\n  1) Chrome, Edge, Firefox 등에서 YouTube에 로그인합니다.\n  2) 해당 브라우저를 완전히 종료합니다. (실행 중이면 쿠키 잠금으로 실패할 수 있음)\n  3) 다운로드 탭 → 「브라우저 쿠키」에서 같은 브라우저를 선택합니다.\n  4) 포맷 선택 또는 다운로드를 다시 시도합니다.\n\n【방법 2】 쿠키 파일 (cookies.txt)\n  1) 브라우저 확장 등으로 Netscape 형식 cookies.txt 를 내보냅니다.\n  2) 다운로드 탭 → 「파일 선택」으로 그 파일을 지정합니다.\n\n【참고】\n  • 본인 계정 쿠키만 사용하세요.\n  • 쿠키는 PC 안에만 저장되며 외부로 전송되지 않습니다.\n  • 「로그인 초기화」로 설정을 지울 수 있습니다.\n  • 공개 영상만 받을 때는 로그인 없이 사용해도 됩니다.",
        "help_py_title": "1. Python 설치 (필수)",
        "help_py_body": "• Windows에는 Python이 기본으로 들어있지 않습니다.\n• Python을 설치해야 yt-dlp를 원클릭으로 설치할 수 있습니다.\n• 설치할 때 반드시 「Add python.exe to PATH」에 체크하세요.",
        "help_btn_py": "Python 공식 다운로드 페이지 열기",
        "help_btn_py_win": "Windows용 최신 Python 직접 받기 (추천)",
        "help_ytdlp_title": "2. yt-dlp 설치",
        "help_ytdlp_body": "• 상단의 「yt-dlp 설치 / 업데이트」 버튼을 누르면\n  내부적으로 다음 명령을 실행합니다:\n\n    python -m pip install -U \"yt-dlp[default]\"\n\n• YouTube는 JavaScript 런타임(Deno 2.3 이상 권장)도 필요합니다. 상단의 「Deno 설치/업데이트」 버튼으로 설치합니다.",
        "help_ffmpeg_title": "3. ffmpeg 설치",
        "help_ffmpeg_body": "• 영상과 오디오를 합치거나 MP3로 변환할 때 필요합니다.\n• Windows 10/11에는 대부분 winget이 기본으로 들어있습니다.\n• 상단 「ffmpeg 설치 도우미」를 누르면 winget으로 자동 설치를 시도합니다.\n\n  사용하는 명령 예시:\n    winget install --id=Gyan.FFmpeg -e\n\n• winget이 없거나 실패하면 아래 링크에서 직접 받으세요.",
        "help_btn_ff": "ffmpeg 공식 다운로드 페이지",
        "help_btn_gyan": "gyan.dev Windows 빌드 (추천)",
        "help_winget_title": "4. winget이 없는 경우",
        "help_winget_body": "• Microsoft Store에서 「앱 설치 관리자」(App Installer)를 검색해서 설치하세요.\n• 또는 아래 버튼으로 winget 설치 페이지를 열 수 있습니다.",
        "help_btn_winget": "winget (App Installer) 설치 안내 열기",
        "help_order_title": "5. 처음 사용 추천 순서",
        "help_order_body": "1) Python 설치 (Add to PATH 체크)\n2) 이 앱 실행\n3) 「yt-dlp 설치/업데이트」와 「Deno 설치/업데이트」 클릭\n4) 「ffmpeg 설치 도우미」 클릭\n5) 「Pillow 설치/업데이트」 클릭 (썸네일용, 선택)\n6) 「상태 다시 확인」 눌러서 필요한 항목이 ✓ 이면 사용 시작\n7) (선택) 연령제한/봇 검사용 YouTube 로그인 쿠키 설정",
        "help_other_title": "6. 기타 안내",
        "help_other_body": "• 다운로드 기록·설정은 앱 폴더에 저장됩니다 (포터블).\n• 기록: (앱폴더)/data/history.json\n• 설정: (앱폴더)/data/settings.json\n• 패키지: (앱폴더)/packages/\n• Deno: (앱폴더)/tools/deno/\n• 기본 저장: (앱폴더)/downloads/",
        "help_gdl_btn": "gallery-dl 지원 사이트 목록 열기",
    },
    "en": {
        "subtitle": "Very Simple Video Downloader",
        "deps": "Dependencies",
        "tab_dl": "  Download  ",
        "tab_queue": "  Queue  ",
        "tab_hist": "  History  ",
        "tab_help": "  Help  ",
        "tab_adv": "  Advanced  ",
        "url": "Video URL (YouTube, etc.):",
        "paste": "Clear + Paste",
        "paste2": "Paste clipboard",
        "folder": "Save folder:",
        "folder_btn": "Browse",
        "speed": "Speed limit:",
        "speed_hint": "KB/s  (Unlimited or type a number)",
        "unlimited": "Unlimited",
        "single": "Single video only (uncheck for full playlist/channel)",
        "hint_single": "* Single-video mode: only the first video is processed even for playlist URLs.",
        "hint_playlist": "* Playlist mode: full playlist/channel download; folder option available.",
        "btn_ytdlp": "Choose format & download",
        "btn_gdl": "gallery-dl download",
        "btn_cancel": "Cancel download",
        "btn_info": "Info only",
        "log": "Log:",
        "lang": "Language",
        "advanced": "Advanced",
        "ready": "Ready",
        "progress": "Download progress",
        "progress_idle": "Idle",
        "percent": "Progress",
        "dl_speed": "Speed",
        "eta": "ETA",
        "queue_title": "Download queue (sequential / concurrent)",
        "concurrent": "Concurrent downloads:",
        "queue_hint": "Items are added to the queue after format selection. Status updates without popups.",
        "hist_hint": "Double-click or use Choose format & download to download again.",
        "fmt_hint": "Select a format and click Download. You can also double-click a row in the list to start.",
        "fmt_title": "Quality / Format - VSVD",
        "lang_changed": "Language switched to English.",
        "install_ytdlp": "Install/Update yt-dlp",
        "install_deno": "Install/Update Deno",
        "install_gdl": "Install/Update gallery-dl",
        "install_pillow": "Install/Update Pillow",
        "install_ffmpeg": "ffmpeg install helper",
        "recheck": "Recheck status",
        "status_col": "Status",
        "title_col": "Title",
        "format_col": "Format",
        "added_col": "Added",
        "started_col": "Started",
        "finished_col": "Finished",
        "thumb_col": "Thumb",
        "preview_ph": "Preview",
        "date_col": "Date",
        "url_col": "URL",
        "channel_col": "Channel",
        "btn_clear_done": "Clear completed",
        "btn_clear_fail": "Clear failed",
        "btn_cancel_sel": "Cancel selected",
        "btn_resume_sel": "Resume selected",
        "btn_pause_sel": "Pause selected",
        "btn_remove_sel": "Remove selected",
        "completed_msg": "Download finished",
        "save_path": "Save path:",
        "dl_scope": "Download scope:",
        "scope_single": "Single video only",
        "scope_batch": "Full playlist/channel",
        "opts_frame": "Download options",
        "folder_change": "Browse",

        "login_frame": "YouTube login (cookies) — bot check & age-restricted",
        "login_hint": "Age-restricted videos and bot checks need cookies from a logged-in browser. Fully quit the browser first.",
        "browser_cookies": "Browser cookies:",
        "cookie_file": "Cookie file:",
        "cookie_browse": "Browse",
        "login_reset": "Clear login",
        "cookie_note": "* Cookies are stored only on this PC and are never sent elsewhere. A cookie file is preferred when both are set.",
        "help_title": "VSVD Help",
        "help_intro": "This app uses yt-dlp and ffmpeg.\nInstall the programs below before first use.",
        "help_login_title": "YouTube login (cookies) — bot checks & age restriction",
        "help_login_body": "• Cookie login is required for YouTube bot checks or age-restricted videos.\n• The app never asks for your password. It only uses a session already logged in on your browser.\n\n[Method 1] Browser cookies (recommended)\n  1) Sign in to YouTube in Chrome, Edge, Firefox, etc.\n  2) Fully quit that browser (no process left running).\n  3) On the Download tab, choose the same browser under Browser cookies.\n  4) Try format selection or download again.\n\n[Method 2] Cookie file (cookies.txt)\n  1) Export a Netscape-format cookies.txt with a browser extension.\n  2) On the Download tab, use Browse to select that file.\n\n[Notes]\n  • Use only your own account cookies.\n  • Cookies stay in local settings and are not uploaded.\n  • Use Clear login to remove saved cookie settings.\n  • Public videos work without login.",
        "help_py_title": "1. Install Python (required)",
        "help_py_body": "• Windows does not include Python by default.\n• Python is required for one-click yt-dlp install.\n• Check Add python.exe to PATH during setup.",
        "help_btn_py": "Open Python download page",
        "help_btn_py_win": "Download latest Python for Windows (recommended)",
        "help_ytdlp_title": "2. Install yt-dlp",
        "help_ytdlp_body": "• Click Install/Update yt-dlp at the top.\n  It runs:\n\n    python -m pip install -U \"yt-dlp[default]\"\n\n• YouTube also needs a JavaScript runtime (Deno 2.3+ recommended). Use the Install/Update Deno button at the top.",
        "help_ffmpeg_title": "3. Install ffmpeg",
        "help_ffmpeg_body": "• Needed to merge video/audio and convert to MP3.\n• Windows 10/11 usually include winget.\n• Use ffmpeg install helper for automatic install.\n\n  Example:\n    winget install --id=Gyan.FFmpeg -e\n\n• If winget is missing, download from the links below.",
        "help_btn_ff": "ffmpeg official downloads",
        "help_btn_gyan": "gyan.dev Windows builds (recommended)",
        "help_winget_title": "4. If winget is missing",
        "help_winget_body": "• Install App Installer from the Microsoft Store.\n• Or open the winget guide with the button below.",
        "help_btn_winget": "Open winget (App Installer) guide",
        "help_order_title": "5. Recommended first-run steps",
        "help_order_body": "1) Install Python (check Add to PATH)\n2) Run this app\n3) Click Install/Update yt-dlp and Install/Update Deno\n4) Click ffmpeg install helper\n5) Click Install/Update Pillow (optional, thumbnails)\n6) Click Recheck status until required items show OK\n7) (Optional) Set YouTube login cookies for age-restricted / bot-check videos",
        "help_other_title": "6. Other notes",
        "help_other_body": "• History and settings are stored next to the app (portable).\n• History: (app)/data/history.json\n• Settings: (app)/data/settings.json\n• Packages: (app)/packages/\n• Deno: (app)/tools/deno/\n• Default downloads: (app)/downloads/",
        "help_gdl_btn": "Open gallery-dl supported sites list",
    },
}


def make_round_icon(size: int, color: str = "#FF00FF") -> tk.PhotoImage:
    """단색 원형 아이콘을 코드로 생성 (원 바깥은 투명)."""
    img = tk.PhotoImage(width=size, height=size)
    r = size / 2
    for y in range(size):
        half = (r * r - (y + 0.5 - r) ** 2) ** 0.5
        img.put(color, to=(round(r - half), y, round(r + half), y + 1))
    return img


class VideoDownloaderApp:
    def __init__(self, root):
        self.root = root
        self.root.title("VSVD")
        self.root.geometry(f"820x{min(800, self.root.winfo_screenheight() - 80)}")
        self.root.resizable(True, True)
        # 둥근 마젠타 아이콘: 메인 창, 팝업 창, 작업 표시줄, 상단 제목에 사용
        self._icons = {}
        try:
            if os.name == "nt":
                # 작업 표시줄에 Python 아이콘 대신 앱 아이콘이 나오도록 지정
                import ctypes
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VSVD.Downloader")
        except Exception:
            pass
        try:
            self._icons = {n: make_round_icon(n) for n in (16, 24, 32, 48, 64)}
            self.root.iconphoto(True, *(self._icons[n] for n in (64, 48, 32, 16)))
        except Exception:
            pass

        # 포터블: 모든 데이터는 exe/py 와 같은 폴더(하위)에 저장
        self.app_dir = get_app_dir()
        self.data_dir = os.path.join(self.app_dir, "data")
        self.output_path = os.path.join(self.app_dir, "downloads")
        self.history_file = os.path.join(self.data_dir, "history.json")
        self.settings_file = os.path.join(self.data_dir, "settings.json")
        self.queue_file = os.path.join(self.data_dir, "queue.json")
        self.thumb_dir = os.path.join(self.data_dir, "thumbs")
        for _d in (self.data_dir, self.output_path, self.thumb_dir, get_local_packages_dir()):
            try:
                os.makedirs(_d, exist_ok=True)
            except Exception:
                pass
        self._migrate_legacy_home_data()

        self.download_queue = []  # 대기/진행/완료 작업 목록
        self.queue_lock = threading.Lock()
        # 파일 저장/기록 수정용. 이 잠금을 잡은 채로 워커 스레드에서 Tk 를 호출하지 말 것
        self._file_lock = threading.RLock()
        self._thumb_cache = {}
        self._history_rows = {}
        self._gallery_proc = None
        self.history = self.load_history()
        self.active_jobs = {}  # job_id -> cancel Event
        self.max_concurrent = tk.IntVar(value=1)
        self.speed_limit = tk.StringVar(value="무제한")  # 무제한 또는 KB/s 숫자
        # YouTube 로그인(쿠키) — 봇검사/연령제한 대응
        self.cookie_browser = tk.StringVar(value="")
        self.cookie_file = tk.StringVar(value="")
        self.lang = tk.StringVar(value="ko")
        self.install_cmds = {k: list(v) for k, v in DEFAULT_INSTALL_CMDS.items()}
        self.run_cmds = {k: list(v) for k, v in DEFAULT_RUN_CMDS.items()}
        self._load_settings()
        # 언어에 맞춰 무제한 표시 통일
        if self.speed_limit.get() in ("무제한", "Unlimited"):
            self.speed_limit.set("Unlimited" if self.lang.get() == "en" else "무제한")

        ensure_local_packages_path()
        self.ytdlp_ok = try_import_ytdlp()
        self.ffmpeg_ok = self.check_ffmpeg()
        self.gallerydl_ok = check_gallery_dl()
        self.pil_ok = try_import_pillow()
        self._deno_installing = False
        self._refresh_deno_state()

        # 레거시 단일 다운로드 플래그 (큐 워커가 사용)
        self.cancel_flag = threading.Event()
        self.is_downloading = False

        self._load_queue()
        self.create_widgets()
        self.refresh_history_tree()
        self.refresh_queue_tree()
        self.update_dep_status()
        self._start_queue_dispatcher()
        self.apply_language()
        self._log_js_runtime_hint()

        if not self.ytdlp_ok or not self.ffmpeg_ok or not self.deno_ok:
            self.root.after(400, self.show_first_run_notice)

    # ==================== 의존성 ====================
    def check_ffmpeg(self) -> bool:
        return shutil.which("ffmpeg") is not None

    def _refresh_deno_state(self):
        ensure_deno_path()
        self.deno_version = read_deno_version()
        self.deno_ok = bool(self.deno_version and self.deno_version >= DENO_MIN_VERSION)

    def _log_js_runtime_hint(self):
        if self.ytdlp_ok and not self.deno_ok:
            self.log("[안내] Deno 2.3 이상이 없어 YouTube 일부/전체 포맷이 보이지 않을 수 있습니다. "
                     "상단의 [Deno 설치/업데이트] 버튼을 눌러주세요.")

    def update_dep_status(self):
        en = self.lang.get() == "en"
        labels = [
            ("ytdlp_status_label", "yt-dlp", self.ytdlp_ok),
            ("ffmpeg_status_label", "ffmpeg", self.ffmpeg_ok),
            ("gallerydl_status_label", "gallery-dl", self.gallerydl_ok),
            ("pillow_status_label", "Pillow", self.pil_ok),
        ]
        for attr, name, ok in labels:
            widget = getattr(self, attr, None)
            if widget is None:
                continue
            if ok:
                text = f"✓ {name} " + ("installed" if en else "설치됨")
            else:
                text = f"✗ {name} " + ("missing" if en else "없음")
            widget.config(text=text, foreground="#228B22" if ok else "#CC0000")

        widget = getattr(self, "deno_status_label", None)
        if widget is not None:
            if self.deno_version:
                version = ".".join(map(str, self.deno_version))
                if self.deno_ok:
                    text = f"✓ Deno {version}"
                else:
                    text = f"✗ Deno {version} " + ("outdated" if en else "구버전")
            else:
                text = "✗ Deno " + ("missing" if en else "없음")
            widget.config(text=text, foreground="#228B22" if self.deno_ok else "#CC0000")

        # 다운로드/포맷 조회 중에는 버튼 상태를 되살리지 않음
        if self.is_downloading:
            return
        state = "normal" if self.ytdlp_ok else "disabled"
        self.download_btn.config(state=state)
        self.info_btn.config(state=state)
        self.gallery_btn.config(state="normal" if self.gallerydl_ok else "disabled")

    def show_first_run_notice(self):
        missing = []
        if not self.ytdlp_ok:
            missing.append("yt-dlp")
        if not self.ffmpeg_ok:
            missing.append("ffmpeg")
        if not self.deno_ok:
            missing.append("Deno")
        msg = (
            f"다음 프로그램이 설치되어 있지 않습니다:\n→ {', '.join(missing)}\n\n"
            "상단의 [설치 / 업데이트] 버튼을 눌러 원클릭으로 설치할 수 있습니다.\n\n"
            "※ ffmpeg는 영상+오디오 합치기와 MP3 변환에 필요합니다."
        )
        messagebox.showinfo("초기 설정 안내", msg)

    # ==================== 기록 ====================
    def _migrate_legacy_home_data(self):
        """이전 버전(사용자 홈) 설정/기록을 앱 폴더로 1회 복사."""
        try:
            home = os.path.expanduser("~")
            pairs = [
                (os.path.join(home, ".video_downloader_history.json"), self.history_file),
                (os.path.join(home, ".vsvd_settings.json"), self.settings_file),
                (os.path.join(home, ".video_downloader_queue.json"), self.queue_file),
            ]
            for src, dst in pairs:
                if os.path.isfile(src) and not os.path.isfile(dst):
                    try:
                        shutil.copy2(src, dst)
                    except Exception:
                        pass
            old_thumbs = os.path.join(home, ".vsvd_thumbs")
            if os.path.isdir(old_thumbs) and os.path.isdir(self.thumb_dir):
                try:
                    # 새 thumbs 가 비어 있을 때만 일부 복사
                    if not os.listdir(self.thumb_dir):
                        for name in os.listdir(old_thumbs)[:500]:
                            s = os.path.join(old_thumbs, name)
                            d = os.path.join(self.thumb_dir, name)
                            if os.path.isfile(s) and not os.path.exists(d):
                                shutil.copy2(s, d)
                except Exception:
                    pass
        except Exception:
            pass

    def load_history(self):
        if os.path.exists(self.history_file):
            try:
                with open(self.history_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, list):
                    raise ValueError("history is not a list")
                return [h for h in data if isinstance(h, dict)]
            except Exception:
                backup_corrupt_file(self.history_file)
        return []

    def save_history(self):
        try:
            with self._file_lock:
                atomic_write_json(self.history_file, self.history)
        except Exception as e:
            self.log(f"[경고] 기록 저장 실패: {e}")

    def _repair_interpreter(self, parts: list) -> list:
        """저장된 명령의 Python 경로를 {python} 으로 보정 (다른 PC 이동, 공백 경로 분리 문제)."""
        parts = [str(x) for x in parts]
        if "-m" not in parts or parts[0] == "{python}":
            return parts
        k = parts.index("-m")
        if k < 1:
            return parts
        own = parts[0] == sys.executable
        if not own and "python" not in " ".join(parts[:k]).lower():
            return parts
        if k == 1 and not own and (os.path.isfile(parts[0]) or shutil.which(parts[0])):
            return parts  # 사용자가 지정한 유효한 인터프리터
        return ["{python}"] + parts[k:]

    def _normalize_install_cmd(self, key: str, cmd: list) -> list:
        """옛 설정(시스템 pip 설치)을 앱 폴더 --target 설치 형태로 보정."""
        if key not in ("ytdlp", "gallerydl", "pillow"):
            return list(cmd)
        parts = self._repair_interpreter(cmd)
        if key == "ytdlp":
            parts = ["yt-dlp[default]" if p == "yt-dlp" else p for p in parts]
        # 이미 {packages} 또는 --target 있으면 패키지명만 확인
        pkg_name = {"ytdlp": "yt-dlp", "gallerydl": "gallery-dl", "pillow": "Pillow"}.get(key, key)
        has_target = "--target" in parts or "-t" in parts or any("{packages}" in p for p in parts)
        if has_target:
            if pkg_name not in parts and not any(pkg_name in p for p in parts):
                parts.append(pkg_name)
            return parts
        # 기본 로컬 설치 명령으로 교체
        return list(DEFAULT_INSTALL_CMDS.get(key) or parts)

    def _load_settings(self):
        try:
            if os.path.exists(self.settings_file):
                with open(self.settings_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data.get("install_cmds"), dict):
                    for k, v in data["install_cmds"].items():
                        if isinstance(v, list) and v:
                            self.install_cmds[k] = self._normalize_install_cmd(k, v)
                if isinstance(data.get("run_cmds"), dict):
                    for k, v in data["run_cmds"].items():
                        if isinstance(v, list) and v:
                            self.run_cmds[k] = self._repair_interpreter(v)
                if data.get("lang") in ("ko", "en"):
                    self.lang.set(data["lang"])
                if data.get("speed_limit"):
                    self.speed_limit.set(str(data["speed_limit"]))
                if data.get("max_concurrent"):
                    try:
                        self.max_concurrent.set(max(1, min(5, int(data["max_concurrent"]))))
                    except Exception:
                        pass
                if data.get("output_path"):
                    op = str(data["output_path"])
                    # 상대 경로면 앱 폴더 기준으로 해석 (폴더 이동 후에도 동작)
                    if not os.path.isabs(op):
                        op = os.path.normpath(os.path.join(self.app_dir, op))
                    if os.path.isdir(op):
                        self.output_path = op
                if "cookie_browser" in data:
                    self.cookie_browser.set(data.get("cookie_browser") or "")
                if data.get("cookie_file"):
                    cf = str(data["cookie_file"])
                    if cf and not os.path.isabs(cf):
                        cf = os.path.normpath(os.path.join(self.app_dir, cf))
                    self.cookie_file.set(cf)
        except Exception:
            backup_corrupt_file(self.settings_file)

    def _get_max_concurrent(self) -> int:
        try:
            value = int(self.max_concurrent.get())
        except Exception:
            value = 1  # 입력란이 비었거나 숫자가 아닌 경우
        return max(1, min(5, value))

    def _path_for_settings(self, path: str) -> str:
        """가능하면 앱 폴더 기준 상대 경로로 저장 (포터블)."""
        if not path or not str(path).strip():
            return ""
        try:
            path = os.path.abspath(os.path.expanduser(str(path)))
            app = os.path.abspath(self.app_dir)
            # Windows 대소문자/구분자 차이 보정
            path_n = os.path.normcase(path)
            app_n = os.path.normcase(app)
            if path_n == app_n or path_n.startswith(app_n + os.sep):
                rel = os.path.relpath(path, app)
                return rel if rel != "." else "."
        except Exception:
            pass
        return path

    def _save_settings(self):
        try:
            data = {
                "lang": self.lang.get(),
                "install_cmds": self.install_cmds,
                "run_cmds": getattr(self, "run_cmds", DEFAULT_RUN_CMDS),
                "speed_limit": self.speed_limit.get(),
                "max_concurrent": self._get_max_concurrent(),
                "output_path": self._path_for_settings(self.output_path),
                "cookie_browser": self.cookie_browser.get() if hasattr(self, "cookie_browser") else "",
                "cookie_file": self._path_for_settings(self.cookie_file.get())
                if (hasattr(self, "cookie_file") and self.cookie_file.get())
                else "",
                "version": APP_VERSION,
                "portable": True,
            }
            atomic_write_json(self.settings_file, data)
        except Exception as e:
            try:
                self.log(f"[경고] 설정 저장 실패: {e}")
            except Exception:
                pass

    def t(self, key: str) -> str:
        lang = self.lang.get() if hasattr(self, "lang") else "ko"
        return I18N.get(lang, I18N["ko"]).get(key, I18N["ko"].get(key, key))

    def _on_lang_change(self, event=None):
        val = self.lang_combo.get()
        self.lang.set("en" if val == "English" else "ko")
        self._save_settings()
        self.apply_language()
        # 변경 확인 메시지 (선택한 언어로)
        messagebox.showinfo("VSVD", self.t("lang_changed"))

    def apply_language(self):
        """주요 UI 문구 언어 적용 — 영어 선택 시 확실히 보이도록"""
        try:
            self.root.title("VSVD")
            if hasattr(self, "subtitle_label"):
                self.subtitle_label.config(text=f"  {self.t('subtitle')}")
            if hasattr(self, "deps_frame"):
                self.deps_frame.config(text=self.t("deps"))
            if hasattr(self, "notebook"):
                tabs = [
                    (self.tab_download, "tab_dl"),
                    (self.tab_queue, "tab_queue"),
                    (self.tab_history, "tab_hist"),
                    (self.tab_help, "tab_help"),
                ]
                if hasattr(self, "tab_adv"):
                    tabs.append((self.tab_adv, "tab_adv"))
                for tab, key in tabs:
                    try:
                        self.notebook.tab(tab, text=self.t(key))
                    except Exception:
                        pass
            # 다운로드 탭
            for attr, key in [
                ("lbl_url", "url"), ("btn_paste", "paste"),
                ("lbl_folder", "folder"), ("btn_folder", "folder_btn"),
                ("lbl_speed", "speed"), ("lbl_speed_hint", "speed_hint"),
                ("lbl_log", "log"), ("lbl_progress", "progress"),
                ("btn_cancel_sel", "btn_cancel_sel"), ("btn_resume_sel", "btn_resume_sel"),
                ("btn_pause_sel", "btn_pause_sel"), ("btn_remove_sel", "btn_remove_sel"),
                ("btn_clear_done", "btn_clear_done"), ("btn_clear_fail", "btn_clear_fail"),
            ]:
                w = getattr(self, attr, None)
                if w is not None:
                    try:
                        w.config(text=self.t(key))
                    except Exception:
                        pass
            if hasattr(self, "playlist_check"):
                self.playlist_check.config(text=self.t("single"))
            if hasattr(self, "download_btn"):
                self.download_btn.config(text=self.t("btn_ytdlp"))
            if hasattr(self, "gallery_btn"):
                self.gallery_btn.config(text=self.t("btn_gdl"))
            if hasattr(self, "cancel_btn"):
                self.cancel_btn.config(text=self.t("btn_cancel"))
            if hasattr(self, "info_btn"):
                self.info_btn.config(text=self.t("btn_info"))
            if hasattr(self, "playlist_hint"):
                if self.no_playlist.get():
                    self.playlist_hint.config(text=self.t("hint_single"))
                else:
                    self.playlist_hint.config(text=self.t("hint_playlist"))
            # 속도 콤보 무제한 표시
            if hasattr(self, "speed_combo"):
                vals = [self.t("unlimited"), "256", "512", "1024", "2048", "4096", "8192"]
                cur = self.speed_limit.get()
                if cur in ("무제한", "Unlimited"):
                    self.speed_limit.set(self.t("unlimited"))
                self.speed_combo.configure(values=vals)
            # 대기열
            if hasattr(self, "lbl_queue_title"):
                self.lbl_queue_title.config(text=self.t("queue_title"))
            if hasattr(self, "lbl_concurrent"):
                self.lbl_concurrent.config(text=self.t("concurrent"))
            if hasattr(self, "qhint"):
                self.qhint.config(text=self.t("queue_hint"))
            if hasattr(self, "queue_preview") and not self.queue_tree.selection():
                self.queue_preview.config(text=self.t("preview_ph"))
            if hasattr(self, "hist_hint_lbl"):
                self.hist_hint_lbl.config(text=self.t("hist_hint"))

            try:
                self.refresh_help_content()
            except Exception:
                pass
            if hasattr(self, "login_frame"):
                try:
                    self.login_frame.config(text=self.t("login_frame"))
                except Exception:
                    pass
            for attr, key in [
                ("login_hint_lbl", "login_hint"),
                ("lbl_browser_cookies", "browser_cookies"),
                ("lbl_cookie_file", "cookie_file"),
                ("btn_cookie_browse", "cookie_browse"),
                ("btn_login_reset", "login_reset"),
                ("cookie_note_lbl", "cookie_note"),
            ]:
                w = getattr(self, attr, None)
                if w is not None:
                    try:
                        w.config(text=self.t(key))
                    except Exception:
                        pass
            if hasattr(self, "cookie_status_lbl"):
                try:
                    self.cookie_status_lbl.config(text=self._cookie_status_text())
                except Exception:
                    pass
            # Tree headings
            if hasattr(self, "queue_tree"):
                try:
                    self.queue_tree.heading("#0", text=self.t("thumb_col"))
                    self.queue_tree.heading("status", text=self.t("status_col"))
                    self.queue_tree.heading("title", text=self.t("title_col"))
                    self.queue_tree.heading("channel", text=self.t("channel_col"))
                    self.queue_tree.heading("format", text=self.t("format_col"))
                    self.queue_tree.heading("added", text=self.t("added_col"))
                    try:
                        self.queue_tree.heading("started", text=self.t("started_col"))
                        self.queue_tree.heading("finished", text=self.t("finished_col"))
                    except Exception:
                        pass
                    self._refresh_queue_filter_counts()
                except Exception:
                    pass
            if hasattr(self, "history_tree"):
                try:
                    self.history_tree.heading("#0", text=self.t("thumb_col"))
                    self.history_tree.heading("date", text=self.t("date_col"))
                    self.history_tree.heading("title", text=self.t("title_col"))
                    self.history_tree.heading("channel", text=self.t("channel_col"))
                    self.history_tree.heading("url", text=self.t("url_col"))
                except Exception:
                    pass
            # 설치 버튼
            for attr, key in [
                ("btn_inst_ytdlp", "install_ytdlp"),
                ("btn_inst_gdl", "install_gdl"),
                ("btn_inst_pillow", "install_pillow"),
                ("btn_inst_deno", "install_deno"),
                ("btn_inst_ffmpeg", "install_ffmpeg"),
                ("btn_recheck", "recheck"),
            ]:
                w = getattr(self, attr, None)
                if w is not None:
                    try:
                        w.config(text=self.t(key))
                    except Exception:
                        pass
            if hasattr(self, "ytdlp_status_label"):
                self.update_dep_status()
            # 진행률 패널
            if hasattr(self, "progress_frame"):
                try:
                    self.progress_frame.config(text=self.t("progress"))
                except Exception:
                    pass
            if hasattr(self, "progress_detail_var") and not self.is_downloading:
                self.progress_detail_var.set(self.t("progress_idle"))
            if hasattr(self, "status_var"):
                if self.status_var.get() in ("준비됨", "Ready", ""):
                    self.status_var.set(self.t("ready"))
            # 트리 헤더
            if hasattr(self, "queue_tree"):
                try:
                    self.queue_tree.heading("#0", text=self.t("thumb_col"))
                    self.queue_tree.heading("status", text=self.t("status_col"))
                    self.queue_tree.heading("title", text=self.t("title_col"))
                    self.queue_tree.heading("format", text=self.t("format_col"))
                    self.queue_tree.heading("added", text=self.t("added_col"))
                    self.queue_tree.heading("started", text=self.t("started_col"))
                    self.queue_tree.heading("finished", text=self.t("finished_col"))
                except Exception:
                    pass
            if hasattr(self, "history_tree"):
                try:
                    self.history_tree.heading("#0", text=self.t("thumb_col"))
                    self.history_tree.heading("date", text=self.t("date_col"))
                    self.history_tree.heading("title", text=self.t("title_col"))
                    self.history_tree.heading("url", text=self.t("url_col"))
                except Exception:
                    pass
        except Exception as e:
            print("apply_language error:", e)

    def add_to_history(self, url: str, title: str = None, thumb: str = None, channel: str = None,
                       filepath: str = None, folder: str = None):
        entry = {
            "url": url,
            "title": title or "제목 없음",
            "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "thumb": thumb or "",
            "channel": channel or "",
            "filepath": filepath or "",
            "folder": folder or "",
        }
        with self._file_lock:
            rest = [h for h in self.history if h.get("url") != url]
            self.history = [entry] + rest[:HISTORY_LIMIT - 1]
        self.save_history()
        self.root.after(0, self.refresh_history_tree)

    # ==================== 썸네일 ====================
    def fetch_thumbnail(self, thumb_url: str, key: str) -> str:
        """썸네일 다운로드 후 로컬 경로 반환. 실패 시 빈 문자열. (워커 스레드에서 호출)"""
        if not thumb_url or not str(thumb_url).lower().startswith(("http://", "https://")):
            return ""
        try:
            safe = hashlib.md5(key.encode("utf-8")).hexdigest()
            dest = os.path.join(self.thumb_dir, f"{safe}.jpg")
            if not os.path.exists(dest):
                tmp = f"{dest}.{threading.get_ident()}.tmp"
                try:
                    with urllib.request.urlopen(thumb_url, timeout=10) as resp, open(tmp, "wb") as out:
                        shutil.copyfileobj(resp, out)
                    os.replace(tmp, dest)
                finally:
                    if os.path.exists(tmp):
                        os.remove(tmp)
            # PIL로 작은 미리보기 생성
            if self.pil_ok and Image is not None:
                try:
                    preview = os.path.join(self.thumb_dir, f"{safe}_sm.jpg")
                    with Image.open(dest) as img:
                        img.thumbnail((240, 135))
                        img.convert("RGB").save(preview, "JPEG", quality=85)
                    return preview
                except Exception:
                    return dest
            return dest
        except Exception as e:
            self.log(f"[썸네일] 실패: {e}")
            return ""

    def _resolve_thumb(self, path: str) -> str:
        """앱 폴더를 옮긴 경우 현재 thumbs 폴더에서 같은 파일을 찾음."""
        if not path:
            return ""
        if os.path.exists(path):
            return path
        moved = os.path.join(self.thumb_dir, os.path.basename(path.replace("\\", "/")))
        return moved if os.path.isfile(moved) else ""

    def load_thumb_image(self, path: str, size=(72, 40)):
        """Treeview용 PhotoImage 로드 (캐시에 보관해 표시 중 사라지지 않게 함)"""
        path = self._resolve_thumb(path)
        if not path or not self.pil_ok or Image is None or ImageTk is None:
            return None
        try:
            key = (path, os.path.getmtime(path), size)
            photo = self._thumb_cache.get(key)
            if photo is None:
                with Image.open(path) as img:
                    img.thumbnail(size)
                    photo = ImageTk.PhotoImage(img)
                self._thumb_cache[key] = photo
            return photo
        except Exception:
            return None

    def _fetch_job_thumbnail(self, job: dict, thumb_url: str):
        path = self.fetch_thumbnail(thumb_url, job["url"])
        if not path:
            return
        with self.queue_lock:
            job["thumb"] = path
        self._save_queue()
        history_changed = False
        with self._file_lock:
            for h in self.history:
                if h.get("url") == job["url"] and not h.get("thumb"):
                    h["thumb"] = path
                    history_changed = True
        if history_changed:
            self.save_history()
            self.root.after(0, self.refresh_history_tree)
        self.root.after(0, self.refresh_queue_tree)

    # ==================== 대기열 ====================
    def enqueue_download(self, url, title, format_id, playlist_folder=None, is_playlist=False, thumb_url=None,
                         sub_langs=None, write_auto_subs=False, extra_audio_ids=None, subs_only=False,
                         channel=None, output_path=None, write_description=False):
        # 8자는 Treeview iid 충돌 여지가 있어 12자로 사용
        job_id = str(uuid.uuid4()).replace("-", "")[:12]
        # 대기열 추가 시점의 저장 경로·속도제한을 고정 저장
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        job = {
            "id": job_id,
            "url": url,
            "title": title or "제목 없음",
            "format_id": format_id,
            "playlist_folder": playlist_folder,
            "is_playlist": bool(is_playlist),
            "status": "대기",
            "thumb": "",
            "thumb_url": thumb_url or "",
            "error": "",
            "added": now,
            "started": "",
            "finished": "",
            "output_path": output_path or self.output_path,
            "speed_limit": self.speed_limit.get(),
            "sub_langs": list(sub_langs or []),
            "write_auto_subs": bool(write_auto_subs),
            "extra_audio_ids": list(extra_audio_ids or []),
            "subs_only": bool(subs_only),
            "channel": channel or "",
            "write_description": bool(write_description),
        }
        with self.queue_lock:
            self.download_queue.append(job)
        self._save_queue()
        if thumb_url:
            # 썸네일 내려받기가 화면을 멈추지 않도록 별도 스레드
            threading.Thread(target=self._fetch_job_thumbnail, args=(job, thumb_url), daemon=True).start()
        self.log(f"[대기열] 추가: {title} ({job_id})")
        self.root.after(0, self.refresh_queue_tree)
        self.status_var.set(f"대기열에 추가됨: {title}")

    def _queue_filter_match(self, status: str, filt: str) -> bool:
        st = status or ""
        if filt in ("all", "전체", ""):
            return True
        if filt in ("waiting", "대기"):
            return st == "대기"
        if filt in ("running", "진행", "다운로드중"):
            return st in ("다운로드중", "취소중")
        if filt in ("done", "완료"):
            return st == "완료"
        if filt in ("failed", "실패"):
            return st == "실패"
        if filt in ("cancelled", "취소"):
            return st in ("취소", "일시정지")
        return True

    def set_queue_filter(self, filt: str):
        self.queue_filter = filt or "all"
        self.refresh_queue_tree()
        self._update_queue_filter_buttons()

    def _update_queue_filter_buttons(self):
        self._refresh_queue_filter_counts()

    def refresh_queue_tree(self):
        if not hasattr(self, "queue_tree"):
            return
        try:
            selected = self.queue_tree.selection()
            scroll_top = self.queue_tree.yview()[0]
            self.queue_tree.delete(*self.queue_tree.get_children())
        except Exception:
            return
        filt = getattr(self, "queue_filter", "all")
        with self.queue_lock:
            jobs = [j for j in self.download_queue if self._queue_filter_match(j.get("status", ""), filt)]

        def _time_key(j):
            return (
                (j.get("finished") or "").strip(),
                (j.get("started") or "").strip(),
                (j.get("added") or "").strip(),
                (j.get("title") or ""),
            )

        # 1) 최신 시각 우선 (stable sort 를 위해 먼저 적용)
        jobs.sort(key=_time_key, reverse=True)
        # 2) 전체 탭만 상태 그룹 유지 (진행 → 대기 → 완료 …)
        if filt in ("all", "전체", ""):
            order = {
                "다운로드중": 0, "취소중": 1, "대기": 2, "일시정지": 3,
                "완료": 4, "실패": 5, "취소": 6,
            }
            jobs.sort(key=lambda j: order.get(j.get("status") or "", 9))

        for job in jobs:
            jid = job.get("id") or str(uuid.uuid4()).replace("-", "")[:12]
            job["id"] = jid
            photo = self.load_thumb_image(job.get("thumb") or "", (48, 27))
            vals = (
                job.get("status", ""),
                job.get("title", ""),
                job.get("channel", "") or "",
                job.get("format_id", ""),
                job.get("added", "") or "",
                job.get("started", "") or "",
                job.get("finished", "") or "",
            )
            try:
                if photo:
                    self.queue_tree.insert("", "end", iid=jid, image=photo, values=vals)
                else:
                    self.queue_tree.insert("", "end", iid=jid, values=vals)
            except Exception:
                try:
                    self.queue_tree.insert("", "end", values=vals)
                except Exception:
                    pass
        # 새로고침 후에도 선택과 스크롤 위치 유지
        keep = [i for i in selected if self.queue_tree.exists(i)]
        if keep:
            self.queue_tree.selection_set(keep)
        self.queue_tree.yview_moveto(scroll_top)
        self._refresh_queue_filter_counts()

    def _refresh_queue_filter_counts(self):
        if not hasattr(self, "_queue_filter_btns"):
            return
        with self.queue_lock:
            all_jobs = list(self.download_queue)
        counts = {
            "all": len(all_jobs),
            "waiting": sum(1 for j in all_jobs if j.get("status") == "대기"),
            "running": sum(1 for j in all_jobs if j.get("status") in ("다운로드중", "취소중")),
            "done": sum(1 for j in all_jobs if j.get("status") == "완료"),
            "failed": sum(1 for j in all_jobs if j.get("status") == "실패"),
            "cancelled": sum(1 for j in all_jobs if j.get("status") in ("취소", "일시정지")),
        }
        labels = {
            "all": ("전체", "All"),
            "waiting": ("대기", "Waiting"),
            "running": ("진행", "Running"),
            "done": ("완료", "Done"),
            "failed": ("실패", "Failed"),
            "cancelled": ("취소", "Cancelled"),
        }
        en = self.lang.get() == "en" if hasattr(self, "lang") else False
        for key, btn in self._queue_filter_btns.items():
            lab = labels.get(key, (key, key))[1 if en else 0]
            n = counts.get(key, 0)
            try:
                btn.config(text=f"{lab} ({n})")
            except Exception:
                pass

    def _queue_to_serializable(self, jobs):
        """대기열 저장용: Event 등 비직렬화 항목 제외."""
        out = []
        for j in jobs:
            if j.get("_remove"):
                continue
            try:
                _st = j.get("status") or "대기"
                if _st == "다운로드중":
                    _st = "대기"
                elif _st == "취소중":
                    _st = "취소"
                def _rel(p):
                    p = p or ""
                    if not p:
                        return ""
                    if hasattr(self, "_path_for_settings"):
                        try:
                            return self._path_for_settings(p)
                        except Exception:
                            return p
                    return p
                item = {
                    "id": j.get("id"),
                    "url": j.get("url"),
                    "title": j.get("title"),
                    "format_id": j.get("format_id"),
                    "playlist_folder": j.get("playlist_folder"),
                    "is_playlist": j.get("is_playlist", False),
                    "status": _st,
                    "thumb": j.get("thumb") or "",
                    "thumb_url": j.get("thumb_url") or "",
                    "error": j.get("error") or "",
                    "added": j.get("added") or "",
                    "started": j.get("started") or "",
                    "finished": j.get("finished") or "",
                    "output_path": _rel(j.get("output_path") or ""),
                    "speed_limit": j.get("speed_limit") or "",
                    "sub_langs": list(j.get("sub_langs") or []),
                    "write_auto_subs": bool(j.get("write_auto_subs")),
                    "extra_audio_ids": list(j.get("extra_audio_ids") or []),
                    "subs_only": bool(j.get("subs_only")),
                    "channel": j.get("channel") or "",
                    "write_description": bool(j.get("write_description")),
                    "filepath": _rel(j.get("filepath") or ""),
                    "folder": _rel(j.get("folder") or ""),
                    "main_done": bool(j.get("main_done")),
                }
                out.append(item)
            except Exception:
                continue
        return out

    def _save_queue(self):
        try:
            with self._file_lock:
                with self.queue_lock:
                    jobs = self._queue_to_serializable(self.download_queue)
                atomic_write_json(self.queue_file, jobs)
        except Exception as e:
            print("queue save failed:", e)

    def _load_queue(self):
        try:
            if not os.path.isfile(self.queue_file):
                return
            with open(self.queue_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                raise ValueError("queue is not a list")
            loaded = []
            seen_ids = set()
            for j in data:
                if not isinstance(j, dict) or not j.get("url"):
                    continue
                st = j.get("status") or "대기"
                if st in ("다운로드중", "취소중"):
                    st = "대기" if st == "다운로드중" else "취소"
                j = dict(j)
                j["status"] = st
                jid = (j.get("id") or "").strip() or str(uuid.uuid4()).replace("-", "")[:12]
                if jid in seen_ids:
                    jid = str(uuid.uuid4()).replace("-", "")[:12]
                seen_ids.add(jid)
                j["id"] = jid
                j.setdefault("started", "")
                j.setdefault("finished", "")
                j.setdefault("added", "")
                # 상대 경로 → 앱 폴더 기준 절대 경로
                for key in ("output_path", "folder", "filepath", "thumb"):
                    p = j.get(key) or ""
                    if p and not os.path.isabs(p):
                        j[key] = os.path.normpath(os.path.join(self.app_dir, p))
                loaded.append(j)
            with self.queue_lock:
                self.download_queue = loaded
        except Exception:
            backup_corrupt_file(self.queue_file)

    def _start_queue_dispatcher(self):
        # Tk 변수를 읽고 화면을 갱신하므로 메인 루프에서 실행
        def tick():
            try:
                self._dispatch_queue_jobs()
            except Exception as e:
                self.log(f"[대기열] 실행 오류: {e}")
            self.root.after(800, tick)
        self.root.after(800, tick)

    def _dispatch_queue_jobs(self):
        max_n = self._get_max_concurrent()
        picked = []
        with self.queue_lock:
            slots = max_n - len(self.active_jobs)  # 정지 처리 중인 스레드도 포함
            for j in self.download_queue:
                if len(picked) >= slots:
                    break
                if j.get("status") == "대기" and j["id"] not in self.active_jobs:
                    j["status"] = "다운로드중"
                    j["started"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    j["finished"] = ""
                    self.active_jobs[j["id"]] = threading.Event()
                    picked.append(j["id"])
        if not picked:
            return
        self._save_queue()
        self.refresh_queue_tree()
        for job_id in picked:
            threading.Thread(target=self._run_queue_job, args=(job_id,), daemon=True).start()

    def _run_queue_job(self, job_id: str):
        with self.queue_lock:
            job = next((j for j in self.download_queue if j["id"] == job_id), None)
        if not job:
            self.active_jobs.pop(job_id, None)
            return

        status = "실패"  # 예외 시 UnboundLocalError 방지
        cancel_ev = self.active_jobs.setdefault(job_id, threading.Event())
        # 실행 중 yt-dlp 를 다시 불러와도 이 작업은 같은 클래스를 사용
        ydl_cls = YoutubeDL
        cancel_cls = YtdlpCancelled or DownloadCancelled
        url = job["url"]
        title = job["title"]
        format_id = job["format_id"]
        playlist_folder = job.get("playlist_folder")
        is_playlist = job.get("is_playlist", False)
        job_out = job.get("output_path") or self.output_path
        job_speed = job.get("speed_limit") or self.speed_limit.get()

        self.log(f"\n=== 큐 다운로드 시작 [{job_id}] {title} ===")
        self.log(f"[{job_id}] 저장 경로: {job_out}")

        if ydl_cls is None:
            self.log(f"[{job_id}] yt-dlp 를 불러올 수 없습니다. 설치 상태를 확인하세요.")
            with self.queue_lock:
                for j in self.download_queue:
                    if j["id"] == job_id:
                        j["status"] = "실패"
                        j["error"] = "yt-dlp not available"
                        break
            self.active_jobs.pop(job_id, None)
            self.root.after(0, self.refresh_queue_tree)
            return

        def _fmt_bytes(n):
            try:
                n = float(n)
            except (TypeError, ValueError):
                return "—"
            for unit in ("B", "KB", "MB", "GB", "TB"):
                if n < 1024:
                    return f"{n:.1f}{unit}"
                n /= 1024
            return f"{n:.1f}PB"

        def cancel_hook(d):
            if cancel_ev.is_set():
                raise cancel_cls("취소됨")

        saved_files = []

        def record_file(path):
            saved_files.append(path)
            with self.queue_lock:
                for j in self.download_queue:
                    if j["id"] == job_id:
                        j["filepath"] = path
                        j["folder"] = os.path.dirname(path) or job_out
                        break

        def pp_hook(d):
            # 병합/변환/이동이 끝난 최종 파일 경로를 기록
            if d.get("status") == "finished":
                path = (d.get("info_dict") or {}).get("filepath")
                if path:
                    record_file(path)

        def local_hook(d):
            cancel_hook(d)
            if d.get("status") == "downloading":
                percent = strip_ansi(d.get("_percent_str")).strip()
                speed = strip_ansi(d.get("_speed_str")).strip()
                eta = strip_ansi(d.get("_eta_str")).strip()
                pval = d.get("downloaded_bytes") or 0
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                frag_i = d.get("fragment_index")
                frag_n = d.get("fragment_count")
                if percent:
                    pct_txt = percent
                elif total:
                    try:
                        pct_txt = f"{(pval / total * 100):.1f}%"
                    except Exception:
                        pct_txt = "—"
                else:
                    pct_txt = "—"
                size_txt = f"{_fmt_bytes(pval)}"
                if total:
                    size_txt += f" / {_fmt_bytes(total)}"
                frag_txt = ""
                if frag_i is not None and frag_n:
                    frag_txt = f"조각: {frag_i}/{frag_n}"

                def _ui(pct_txt=pct_txt, speed=speed, eta=eta, size_txt=size_txt, frag_txt=frag_txt, title=title, job_id=job_id):
                    self.status_var.set(f"[{job_id}] {pct_txt} | {speed} | {title[:28]}")
                    if hasattr(self, "progress_detail_var"):
                        self.progress_detail_var.set(f"[{job_id}] {title}")
                    if hasattr(self, "progress_percent_var"):
                        self.progress_percent_var.set(f"{self.t('percent')}: {pct_txt}")
                    if hasattr(self, "progress_speed_var"):
                        self.progress_speed_var.set(f"{self.t('dl_speed')}: {speed or '—'}")
                    if hasattr(self, "progress_eta_var"):
                        self.progress_eta_var.set(f"{self.t('eta')}: {eta or '—'}")
                    if hasattr(self, "progress_size_var"):
                        self.progress_size_var.set(f"용량: {size_txt}")
                    if hasattr(self, "progress_frag_var"):
                        self.progress_frag_var.set(frag_txt)
                self.root.after(0, _ui)
            elif d.get("status") == "finished":
                fn = d.get("filename") or ""
                if fn:
                    self.log(f"[{job_id}] 저장 → {fn}")
                    record_file(fn)
                def _done():
                    if hasattr(self, "progress_percent_var"):
                        self.progress_percent_var.set(f"{self.t('percent')}: 100%")
                    if hasattr(self, "progress_frag_var"):
                        self.progress_frag_var.set("후처리/병합 중…" if self.lang.get() == "ko" else "Post-processing…")
                self.root.after(0, _done)

        try:
            if playlist_folder:
                out_dir = os.path.join(job_out, safe_folder_name(playlist_folder))
                name_tmpl = "%(playlist_index)03d - %(title)s"
            else:
                out_dir = job_out
                name_tmpl = "%(title)s"
            os.makedirs(out_dir, exist_ok=True)
            outtmpl = os.path.join(escape_outtmpl(out_dir), name_tmpl + ".%(ext)s")

            opts = {
                "outtmpl": outtmpl,
                "quiet": False,
                "no_warnings": False,
                "progress_hooks": [local_hook],
                "postprocessor_hooks": [pp_hook],
                "ignoreerrors": bool(is_playlist),
                "overwrites": False,
                "continuedl": True,  # 재개 시 이어받기
            }
            # 단일 선택이면 순수 플레이리스트 URL 이어도 첫 영상만
            if is_playlist:
                opts["noplaylist"] = False
            else:
                opts["noplaylist"] = True
                opts["playlist_items"] = "1"
            opts = self._apply_cookie_opts(opts)
            self.log(f"[{job_id}] 로그인: {self._cookie_status_text()}")
            # 설명 파일 (선택)
            if job.get("write_description", False):
                opts["writedescription"] = True
                self.log(f"[{job_id}] 설명 파일 저장")
            # 속도 제한 (대기열 등록 시점 값, KB/s). 무제한이면 생략
            if job_speed and str(job_speed).strip() not in ("무제한", "Unlimited"):
                m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(k|kb|kb/s|m|mb|mb/s)?", str(job_speed).strip().lower())
                rate = float(m.group(1)) * (1024 if (m.group(2) or "").startswith("m") else 1) if m else 0
                if rate > 0:
                    opts["ratelimit"] = int(rate * 1024)
                    self.log(f"[{job_id}] 속도 제한: {rate:g} KB/s")
                else:
                    self.log(f"[{job_id}] [경고] 속도 제한 값 '{job_speed}' 을(를) 해석할 수 없어 무제한으로 받습니다.")

            # 자막 (영상/오디오와 함께)
            sub_langs = list(job.get("sub_langs") or [])
            write_auto = bool(job.get("write_auto_subs"))
            manual_subs_only = bool(job.get("subs_only")) or (format_id == "subs_manual_only")
            if format_id == "subs_manual_only":
                write_auto = False
            want_subs = bool(sub_langs) or write_auto or manual_subs_only
            if want_subs:
                opts["writesubtitles"] = True
                opts["writeautomaticsub"] = write_auto
                concrete = [x for x in sub_langs if x and x != "all"]
                if concrete:
                    opts["subtitleslangs"] = concrete
                elif ("all" in sub_langs or manual_subs_only) and not write_auto:
                    # 언어를 생략하면 yt-dlp 는 한 가지 언어만 받음
                    opts["subtitleslangs"] = ["all", "-live_chat"]
                opts["subtitlesformat"] = "srt/vtt/best"
                # 자막 실패는 경고로 처리 (영상 실패는 아래 반환값으로 확인)
                opts["ignoreerrors"] = True
                self.log(
                    f"[{job_id}] 자막 옵션: langs={opts.get('subtitleslangs', '(yt-dlp 기본)')} "
                    f"auto={write_auto}"
                )

            video_presets = {
                "best": "bv*+ba/b",
                "best_avc": "bv*[vcodec^=avc]+ba/b",
                "best_vp9": "bv*[vcodec~='^vp0?9']+ba/b",
                "best_av1": "bv*[vcodec^=av01]+ba/b",
                "subs_manual_only": "bv*+ba/b",
            }
            audio_presets = {
                "best_aac": ("ba[acodec^=mp4a]/bestaudio/best", "m4a", "0"),
                "best_opus": ("ba[acodec^=opus]/bestaudio/best", "opus", "0"),
                "bestaudio": ("bestaudio/best", "mp3", "192"),
            }
            if format_id in audio_presets:
                selector, codec, quality = audio_presets[format_id]
                opts["format"] = selector
                opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": codec,
                                           "preferredquality": quality}]
            elif format_id in video_presets:
                opts["format"] = video_presets[format_id]
                opts["merge_output_format"] = "mp4"
            else:
                f = str(format_id)
                # 오디오 전용 / 음성 포함 / 영상 전용 순으로, 선택한 포맷을 유지
                opts["format"] = f"{f}[vcodec=none]/{f}[acodec!=none]/{f}+ba/{f}"
                if is_playlist:
                    opts["format"] += "/bv*+ba/b"  # 항목마다 포맷 ID 가 다를 수 있음
                opts["merge_output_format"] = "mp4"

            # 챕터 메타데이터 (ffmpeg 가 있을 때만)
            if self.ffmpeg_ok:
                pps = list(opts.get("postprocessors") or [])
                pps.append({"key": "FFmpegMetadata", "add_chapters": True})
                opts["postprocessors"] = pps

            main_done = bool(job.get("main_done")) and os.path.isfile(job.get("filepath") or "")
            # 단일 영상 중복 이름 처리 — 병합/변환 후의 최종 확장자로 비교
            if not is_playlist and not main_done:
                try:
                    probe = dict(opts)
                    probe["quiet"] = True
                    probe["skip_download"] = True
                    probe.pop("progress_hooks", None)
                    probe.pop("postprocessor_hooks", None)
                    with ydl_cls(probe) as ydl:
                        info = ydl.extract_info(url, download=False)
                        prepared = None
                        if info and info.get("_type") not in ("playlist", "multi_video"):
                            prepared = ydl.prepare_filename(info)
                    if prepared:
                        stem, ext = os.path.splitext(prepared)
                        if format_id in audio_presets:
                            ext = "." + audio_presets[format_id][1]
                        elif info.get("requested_formats"):
                            ext = ".mp4"
                        wanted = {ext}
                        if format_id in audio_presets:
                            # 변환 전 원본 이름이 기존 동영상과 같으면 변환 후 그 파일이 삭제됨
                            wanted.add(os.path.splitext(prepared)[1])
                        unique_stem, n = stem, 0
                        while any(os.path.exists(unique_stem + e) for e in wanted):
                            n += 1
                            unique_stem = f"{stem} ({n})"
                        if n:
                            opts["outtmpl"] = escape_outtmpl(unique_stem) + ".%(ext)s"
                            self.log(f"[{job_id}] 같은 이름 존재 → {os.path.basename(unique_stem)}")
                except Exception as probe_err:
                    self.log(f"[{job_id}] 파일 이름 확인 생략: {probe_err}")
            cancel_hook(None)

            def run_ydl(run_opts):
                with ydl_cls(run_opts) as ydl:
                    return ydl.download([url])

            try:
                if main_done:
                    self.log(f"[{job_id}] 본편은 이미 받음 → 추가 오디오만 이어서 진행")
                    retcode = 0
                else:
                    retcode = run_ydl(opts)
            except DownloadCancelled:
                raise
            except Exception as dl_err:
                # 자막 옵션 때문에 실패한 경우 → 자막 끄고 영상만 재시도 후 자막만 재시도
                if not want_subs:
                    raise
                self.log(f"[{job_id}] 자막 포함 다운로드 실패, 영상만 재시도: {dl_err}")
                opts_nosub = dict(opts)
                for k in ("writesubtitles", "writeautomaticsub", "subtitleslangs", "subtitlesformat"):
                    opts_nosub.pop(k, None)
                opts_nosub["ignoreerrors"] = bool(is_playlist)
                retcode = run_ydl(opts_nosub)
                try:
                    sub_opts = dict(opts)
                    sub_opts.pop("postprocessors", None)
                    sub_opts["skip_download"] = True
                    sub_opts["ignoreerrors"] = True
                    run_ydl(sub_opts)
                    self.log(f"[{job_id}] 자막 별도 다운로드 시도 완료")
                except DownloadCancelled:
                    raise
                except Exception as sub_err:
                    self.log(f"[{job_id}] 자막 별도 다운로드 실패(영상은 성공): {sub_err}")
            # ignoreerrors 사용 시 실패는 예외가 아니라 반환값으로 옴
            if retcode:
                if not (is_playlist and saved_files):
                    raise RuntimeError("다운로드 실패 — 로그를 확인하세요.")
                warning = "일부 항목 실패 — 기록에서 다시 받으면 빠진 항목만 받습니다."
                self.log(f"[{job_id}] [경고] {warning}")
                with self.queue_lock:
                    job["error"] = warning
            with self.queue_lock:
                job["main_done"] = True
            self._save_queue()

            # 추가 오디오 트랙 (멀티트랙) 개별 다운로드
            audio_base = os.path.join(escape_outtmpl(out_dir), name_tmpl)
            if not is_playlist and job.get("filepath"):
                audio_base = escape_outtmpl(os.path.splitext(job["filepath"])[0])
            for aid in job.get("extra_audio_ids") or []:
                cancel_hook(None)
                try:
                    self.log(f"[{job_id}] 추가 오디오 트랙: {aid}")
                    a_opts = {
                        "outtmpl": audio_base + ".%(format_id)s.%(ext)s",
                        "quiet": False,
                        "format": str(aid),
                        "overwrites": False,
                        "progress_hooks": [cancel_hook],
                        "ignoreerrors": bool(is_playlist),
                    }
                    for k in ("noplaylist", "playlist_items", "ratelimit", "cookiefile", "cookiesfrombrowser"):
                        if k in opts:
                            a_opts[k] = opts[k]
                    if run_ydl(a_opts):
                        self.log(f"[{job_id}] 오디오 {aid} 일부 실패")
                except DownloadCancelled:
                    raise
                except Exception as ae:
                    self.log(f"[{job_id}] 오디오 {aid} 실패: {ae}")

            status = "완료"
            # job 에 기록된 경로 사용 (없으면 저장 폴더)
            fp = job.get("filepath") or ""
            fd = job.get("folder") or job.get("output_path") or self.output_path
            with self.queue_lock:
                for j in self.download_queue:
                    if j["id"] == job_id:
                        fp = j.get("filepath") or fp
                        fd = j.get("folder") or j.get("output_path") or fd
                        j["folder"] = fd
                        break
            self.add_to_history(
                url, title, job.get("thumb") or "",
                channel=job.get("channel") or "",
                filepath=fp,
                folder=fd,
            )
            self.log(f"=== 큐 다운로드 완료 [{job_id}] ===")
            def _done_ui():
                if hasattr(self, "progress_detail_var"):
                    self.progress_detail_var.set(
                        f"완료 ✓ {title[:60]}" if self.lang.get() == "ko" else f"Completed ✓ {title[:60]}"
                    )
                if hasattr(self, "progress_percent_var"):
                    self.progress_percent_var.set("진행률: 100%" if self.lang.get() == "ko" else "Progress: 100%")
                if hasattr(self, "progress_speed_var"):
                    self.progress_speed_var.set("속도: —" if self.lang.get() == "ko" else "Speed: —")
                if hasattr(self, "progress_eta_var"):
                    self.progress_eta_var.set("남은 시간: 완료" if self.lang.get() == "ko" else "ETA: Done")
                if hasattr(self, "progress_frag_var"):
                    self.progress_frag_var.set("다운로드 완료" if self.lang.get() == "ko" else "Download finished")
                self.status_var.set(
                    f"완료: {title[:50]}" if self.lang.get() == "ko" else f"Done: {title[:50]}"
                )
            self.root.after(0, _done_ui)
        except DownloadCancelled:
            # 일시정지 요청이었으면 상태 유지
            status = "취소"
            with self.queue_lock:
                for j in self.download_queue:
                    if j["id"] == job_id and j.get("status") == "일시정지":
                        status = "일시정지"
                        break
            self.log(f"=== 큐 {'일시정지' if status == '일시정지' else '취소'} [{job_id}] ===")
        except Exception as e:
            status = "실패"
            with self.queue_lock:
                for j in self.download_queue:
                    if j["id"] == job_id:
                        j["error"] = str(e)
                        break
            self.log(f"[{job_id}] 오류: {e}")
        finally:
            with self.queue_lock:
                for j in self.download_queue:
                    if j["id"] == job_id:
                        current = j.get("status")
                        requeued = current == "대기" and status != "완료"  # 정지 중 '재개'
                        paused = current == "일시정지" and status == "취소"
                        if not requeued and not paused:
                            j["status"] = status
                        if j["status"] != "대기":
                            j["finished"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        break
                self.download_queue = [
                    j for j in self.download_queue
                    if not (j["id"] == job_id and j.pop("_remove", False))
                ]
                self.active_jobs.pop(job_id, None)
            self._save_queue()
            try:
                self.root.after(0, self.refresh_queue_tree)
                self.root.after(0, lambda s=status, t=title, jid=job_id: self.status_var.set(f"[{jid}] {s}: {t[:40]}"))
            except Exception:
                pass

    def cancel_queue_job(self, job_id=None):
        """선택 작업 취소 (대기/다운로드중 모두). 다중 선택 가능."""
        if job_id is None:
            if not hasattr(self, "queue_tree"):
                return
            sel = self.queue_tree.selection()
            if not sel:
                messagebox.showinfo("알림", "취소할 항목을 선택하세요.")
                return
            ids = list(sel)
        else:
            ids = [job_id]

        cancelled = 0
        with self.queue_lock:
            for j in self.download_queue:
                if j["id"] not in ids:
                    continue
                st = j.get("status")
                if st == "대기":
                    j["status"] = "취소"
                    cancelled += 1
                elif st == "다운로드중":
                    j["status"] = "취소중"
                    cancelled += 1
                    ev = self.active_jobs.get(j["id"])
                    if ev:
                        ev.set()
                elif st == "취소중":
                    ev = self.active_jobs.get(j["id"])
                    if ev:
                        ev.set()
                elif st == "일시정지":
                    j["status"] = "취소"
                    cancelled += 1
        self._save_queue()
        self.refresh_queue_tree()
        if cancelled:
            self.status_var.set(f"{cancelled}개 작업 취소 요청")
            self.log(f"[대기열] {cancelled}개 취소 요청")
        else:
            messagebox.showinfo("알림", "취소할 수 있는 항목이 없습니다.\n(대기 또는 다운로드 중인 항목을 선택하세요)")

    def resume_queue_selected(self):
        """취소/실패 항목을 다시 대기로 넣어 재개 (부분 파일은 yt-dlp가 이어받기 시도)."""
        if not hasattr(self, "queue_tree"):
            return
        sel = self.queue_tree.selection()
        if not sel:
            messagebox.showinfo("알림", "재개할 항목을 선택하세요.")
            return
        resumed = 0
        with self.queue_lock:
            for j in self.download_queue:
                if j["id"] not in sel:
                    continue
                st = j.get("status")
                if st in ("취소", "실패", "일시정지"):
                    j["status"] = "대기"
                    j["error"] = ""
                    resumed += 1
                elif st == "취소중":
                    # 아직 멈추는 중이면 재개 예약 (이전 작업이 끝난 뒤 시작)
                    j.pop("_remove", None)
                    j["status"] = "대기"
                    j["error"] = ""
                    resumed += 1
        self._save_queue()
        self.refresh_queue_tree()
        if resumed:
            self.status_var.set(f"{resumed}개 작업 재개 (대기열)")
            self.log(f"[대기열] {resumed}개 재개 → 대기")
        else:
            messagebox.showinfo(
                "알림",
                "재개할 항목이 없습니다.\n"
                "상태가 「취소」「실패」인 항목을 선택하세요.\n"
                "다운로드 중인 항목은 먼저 취소한 뒤 재개하세요."
            )

    def pause_queue_selected(self):
        """다운로드 중 항목을 일시정지(취소 후 일시정지 표시) — 재개로 다시 시작."""
        if not hasattr(self, "queue_tree"):
            return
        sel = self.queue_tree.selection()
        if not sel:
            messagebox.showinfo("알림", "일시정지할 항목을 선택하세요.")
            return
        n = 0
        with self.queue_lock:
            for j in self.download_queue:
                if j["id"] not in sel:
                    continue
                if j.get("status") == "다운로드중":
                    j["status"] = "일시정지"
                    n += 1
                    ev = self.active_jobs.get(j["id"])
                    if ev:
                        ev.set()
                elif j.get("status") == "대기":
                    j["status"] = "일시정지"
                    n += 1
        self._save_queue()
        self.refresh_queue_tree()
        if n:
            self.status_var.set(f"{n}개 일시정지")
            self.log(f"[대기열] {n}개 일시정지")
        else:
            messagebox.showinfo("알림", "일시정지할 대기/다운로드중 항목이 없습니다.")

    def remove_queue_selected(self):
        if not hasattr(self, "queue_tree"):
            return
        sel = set(self.queue_tree.selection())
        if not sel:
            return
        with self.queue_lock:
            kept = []
            for j in self.download_queue:
                if j["id"] not in sel:
                    kept.append(j)
                    continue
                # 실행 중이면 취소 요청 후, 워커가 끝날 때 목록에서 제거
                if j["id"] in self.active_jobs:
                    j["status"] = "취소중"
                    j["_remove"] = True
                    ev = self.active_jobs.get(j["id"])
                    if ev:
                        ev.set()
                    kept.append(j)
                # 그 외 선택 항목은 목록에서 제거
            self.download_queue = kept
        self._save_queue()
        self.refresh_queue_tree()

    def clear_finished_queue(self):
        """호환: 완료+실패 모두 정리"""
        self.clear_completed_queue()
        self.clear_failed_queue()

    def clear_completed_queue(self):
        with self.queue_lock:
            self.download_queue = [j for j in self.download_queue if j.get("status") != "완료"]
        self._save_queue()
        self.refresh_queue_tree()
        self.status_var.set("완료 항목을 정리했습니다." if self.lang.get() == "ko" else "Cleared completed items.")

    def clear_failed_queue(self):
        with self.queue_lock:
            self.download_queue = [
                j for j in self.download_queue
                if j.get("status") not in ("실패", "취소")
            ]
        self._save_queue()
        self.refresh_queue_tree()
        self.status_var.set("실패/취소 항목을 정리했습니다." if self.lang.get() == "ko" else "Cleared failed/cancelled items.")

    # ==================== UI ====================

    # ==================== YouTube 로그인 (쿠키) ====================
    BROWSER_COOKIE_CHOICES = [
        ("(사용 안 함)", ""),
        ("Chrome", "chrome"),
        ("Chrome Beta", "chrome:beta"),
        ("Edge", "edge"),
        ("Firefox", "firefox"),
        ("Brave", "brave"),
        ("Opera", "opera"),
        ("Chromium", "chromium"),
        ("Vivaldi", "vivaldi"),
        ("Safari", "safari"),
    ]

    def _cookie_status_text(self) -> str:
        cfile = (self.cookie_file.get() or "").strip() if hasattr(self, "cookie_file") else ""
        browser = (self.cookie_browser.get() or "").strip() if hasattr(self, "cookie_browser") else ""
        if cfile and os.path.isfile(cfile):
            return f"쿠키 파일: {os.path.basename(cfile)}"
        if browser:
            return f"브라우저 쿠키: {browser}"
        return "로그인 안 됨 (공개 영상만)"

    def _apply_cookie_opts(self, opts: dict) -> dict:
        """봇 검사·연령제한 대응: 쿠키 파일 또는 브라우저 쿠키를 yt-dlp 옵션에 적용"""
        opts = dict(opts)
        cfile = (self.cookie_file.get() or "").strip() if hasattr(self, "cookie_file") else ""
        browser = (self.cookie_browser.get() or "").strip() if hasattr(self, "cookie_browser") else ""
        if cfile and os.path.isfile(cfile):
            opts["cookiefile"] = cfile
            try:
                self.log(f"[로그인] 쿠키 파일 사용: {cfile}")
            except Exception:
                pass
        elif browser:
            if browser == "chrome:beta":
                opts["cookiesfrombrowser"] = ("chrome", chrome_beta_user_data_dir())
            elif ":" in browser:
                name, profile = browser.split(":", 1)
                opts["cookiesfrombrowser"] = (name, profile)
            else:
                opts["cookiesfrombrowser"] = (browser,)
            try:
                self.log(f"[로그인] 브라우저 쿠키 사용: {browser}")
            except Exception:
                pass
        return opts

    def _on_browser_cookie_change(self, event=None):
        lab = self.browser_combo.get() if hasattr(self, "browser_combo") else "(사용 안 함)"
        val = ""
        for l, v in self.BROWSER_COOKIE_CHOICES:
            if l == lab:
                val = v
                break
        self.cookie_browser.set(val)
        if hasattr(self, "cookie_status_lbl"):
            self.cookie_status_lbl.config(text=self._cookie_status_text())
        self._save_settings()
        self.log(f"[로그인] 브라우저 설정: {lab}")

    def browse_cookie_file(self):
        path = filedialog.askopenfilename(
            title="cookies.txt 선택",
            filetypes=[("Cookie / Text", "*.txt"), ("All files", "*.*")],
        )
        if path:
            self.cookie_file.set(path)
            if hasattr(self, "cookie_status_lbl"):
                self.cookie_status_lbl.config(text=self._cookie_status_text())
            self._save_settings()
            self.log(f"[로그인] 쿠키 파일: {path}")

    def clear_cookie_settings(self):
        self.cookie_file.set("")
        self.cookie_browser.set("")
        if hasattr(self, "browser_combo"):
            self.browser_combo.set("(사용 안 함)")
        if hasattr(self, "cookie_status_lbl"):
            self.cookie_status_lbl.config(text=self._cookie_status_text())
        self._save_settings()
        self.log("[로그인] 쿠키 설정 초기화")


    def refresh_help_content(self):
        """도움말 탭을 현재 언어로 다시 채움 (로그인/쿠키 안내 포함)"""
        if not hasattr(self, "help_frame"):
            return
        for w in self.help_frame.winfo_children():
            w.destroy()
        hf = self.help_frame
        ttk.Label(hf, text=self.t("help_title"), font=("", 13, "bold")).pack(anchor="w", pady=(10, 8), padx=15)
        ttk.Label(hf, text=self.t("help_intro"), justify="left").pack(anchor="w", padx=15)
        ttk.Separator(hf, orient="horizontal").pack(fill="x", padx=15, pady=10)
        ttk.Label(hf, text=self.t("help_login_title"), font=("", 11, "bold")).pack(anchor="w", padx=15)
        ttk.Label(hf, text=self.t("help_login_body"), justify="left").pack(anchor="w", padx=25, pady=4)
        ttk.Separator(hf, orient="horizontal").pack(fill="x", padx=15, pady=10)
        ttk.Label(hf, text=self.t("help_py_title"), font=("", 11, "bold")).pack(anchor="w", padx=15)
        ttk.Label(hf, text=self.t("help_py_body"), justify="left").pack(anchor="w", padx=25, pady=4)
        py_btn = ttk.Frame(hf)
        py_btn.pack(anchor="w", padx=25, pady=4)
        ttk.Button(py_btn, text=self.t("help_btn_py"), command=lambda: webbrowser.open("https://www.python.org/downloads/")).pack(side="left", padx=(0, 8))
        ttk.Button(py_btn, text=self.t("help_btn_py_win"), command=lambda: webbrowser.open("https://www.python.org/downloads/windows/")).pack(side="left")
        ttk.Separator(hf, orient="horizontal").pack(fill="x", padx=15, pady=10)
        ttk.Label(hf, text=self.t("help_ytdlp_title"), font=("", 11, "bold")).pack(anchor="w", padx=15)
        ttk.Label(hf, text=self.t("help_ytdlp_body"), justify="left").pack(anchor="w", padx=25, pady=4)
        ttk.Separator(hf, orient="horizontal").pack(fill="x", padx=15, pady=10)
        ttk.Label(hf, text=self.t("help_ffmpeg_title"), font=("", 11, "bold")).pack(anchor="w", padx=15)
        ttk.Label(hf, text=self.t("help_ffmpeg_body"), justify="left").pack(anchor="w", padx=25, pady=4)
        ff_btn = ttk.Frame(hf)
        ff_btn.pack(anchor="w", padx=25, pady=4)
        ttk.Button(ff_btn, text=self.t("help_btn_ff"), command=lambda: webbrowser.open("https://ffmpeg.org/download.html#build-windows")).pack(side="left", padx=(0, 8))
        ttk.Button(ff_btn, text=self.t("help_btn_gyan"), command=lambda: webbrowser.open("https://www.gyan.dev/ffmpeg/builds/")).pack(side="left")
        ttk.Separator(hf, orient="horizontal").pack(fill="x", padx=15, pady=10)
        ttk.Label(hf, text=self.t("help_winget_title"), font=("", 11, "bold")).pack(anchor="w", padx=15)
        ttk.Label(hf, text=self.t("help_winget_body"), justify="left").pack(anchor="w", padx=25, pady=4)
        ttk.Button(hf, text=self.t("help_btn_winget"), command=lambda: webbrowser.open("https://learn.microsoft.com/windows/package-manager/winget/")).pack(anchor="w", padx=25, pady=4)
        ttk.Separator(hf, orient="horizontal").pack(fill="x", padx=15, pady=10)
        ttk.Label(hf, text=self.t("help_order_title"), font=("", 11, "bold")).pack(anchor="w", padx=15)
        ttk.Label(hf, text=self.t("help_order_body"), justify="left").pack(anchor="w", padx=25, pady=4)
        ttk.Separator(hf, orient="horizontal").pack(fill="x", padx=15, pady=10)
        ttk.Label(hf, text=self.t("help_other_title"), font=("", 11, "bold")).pack(anchor="w", padx=15)
        ttk.Label(hf, text=self.t("help_other_body"), justify="left").pack(anchor="w", padx=25, pady=4)
        ttk.Button(hf, text=self.t("help_gdl_btn"), command=lambda: webbrowser.open("https://github.com/mikf/gallery-dl/blob/master/docs/supportedsites.md")).pack(anchor="w", padx=25, pady=(8, 20))

    def create_widgets(self):
        # ===== 최상단 앱 이름 =====
        title_bar = ttk.Frame(self.root)
        title_bar.pack(fill="x", padx=10, pady=(8, 2))
        if 24 in self._icons:
            ttk.Label(title_bar, image=self._icons[24]).pack(side="left", padx=(0, 6))
        ttk.Label(title_bar, text="VSVD", font=("", 14, "bold")).pack(side="left")
        self.subtitle_label = ttk.Label(title_bar, text="  Very Simple Video Downloader", foreground="#666")
        self.subtitle_label.pack(side="left")

        lang_frame = ttk.Frame(title_bar)
        lang_frame.pack(side="right")
        ttk.Label(lang_frame, text="Language/언어").pack(side="left", padx=(0, 4))
        self.lang_combo = ttk.Combobox(lang_frame, values=["한국어", "English"], width=10, state="readonly")
        self.lang_combo.set("한국어" if self.lang.get() == "ko" else "English")
        self.lang_combo.pack(side="left")
        self.lang_combo.bind("<<ComboboxSelected>>", self._on_lang_change)

        # 썸네일이 잘리지 않도록 행 높이 확보
        style = ttk.Style()
        style.configure("Treeview", rowheight=42)
        # 대기열은 한 화면에 더 많이 보이도록 행을 낮게
        style.configure("Queue.Treeview", rowheight=30)

        # 상단 의존성
        top_frame = ttk.LabelFrame(self.root, text="필수 프로그램 상태", padding=8)
        self.deps_frame = top_frame
        top_frame.pack(fill="x", padx=10, pady=(4, 4))

        status_row = ttk.Frame(top_frame)
        status_row.pack(fill="x")

        self.ytdlp_status_label = ttk.Label(status_row, text="yt-dlp 확인 중...", font=("", 9, "bold"))
        self.ytdlp_status_label.pack(side="left", padx=(5, 12))
        self.ffmpeg_status_label = ttk.Label(status_row, text="ffmpeg 확인 중...", font=("", 9, "bold"))
        self.ffmpeg_status_label.pack(side="left", padx=(5, 12))
        self.gallerydl_status_label = ttk.Label(status_row, text="gallery-dl 확인 중...", font=("", 9, "bold"))
        self.gallerydl_status_label.pack(side="left", padx=(5, 12))
        self.pillow_status_label = ttk.Label(status_row, text="Pillow 확인 중...", font=("", 9, "bold"))
        self.pillow_status_label.pack(side="left", padx=(5, 12))
        self.deno_status_label = ttk.Label(status_row, text="Deno 확인 중...", font=("", 9, "bold"))
        self.deno_status_label.pack(side="left", padx=(5, 12))


        btn_row = ttk.Frame(top_frame)
        btn_row.pack(fill="x", pady=(6, 0))
        buttons = [
            ("btn_inst_ytdlp", "yt-dlp 설치/업데이트", self.install_or_update_ytdlp),
            ("btn_inst_deno", "Deno 설치/업데이트", self.install_or_update_deno),
            ("btn_inst_ffmpeg", "ffmpeg 설치 도우미", self.install_ffmpeg_helper),
            ("btn_inst_gdl", "gallery-dl 설치/업데이트", self.install_or_update_gallerydl),
            ("btn_inst_pillow", "Pillow 설치/업데이트", self.install_or_update_pillow),
            ("btn_recheck", "상태 다시 확인", self.recheck_deps),
        ]
        # 한 줄에 다 넣으면 잘리므로 3열로 배치
        for index, (attr, text, command) in enumerate(buttons):
            button = ttk.Button(btn_row, text=text, command=command)
            button.grid(row=index // 3, column=index % 3, sticky="ew", padx=3, pady=2)
            setattr(self, attr, button)
        for column in range(3):
            btn_row.columnconfigure(column, weight=1)


        # 상태바 (작은 창에서도 잘리지 않도록 노트북보다 먼저 배치)
        self.status_var = tk.StringVar(value="준비됨")
        ttk.Label(self.root, textvariable=self.status_var, relief="sunken", anchor="w").pack(side="bottom", fill="x")

        # 노트북
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=6)

        # ===== 탭 1: 다운로드 =====
        self.tab_download = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_download, text="  다운로드  ")

        url_label_row = ttk.Frame(self.tab_download)
        url_label_row.pack(fill="x", padx=15, pady=(10, 4))
        self.lbl_url = ttk.Label(url_label_row, text="영상 URL (YouTube 등):")
        self.lbl_url.pack(side="left")

        url_row = ttk.Frame(self.tab_download)
        url_row.pack(fill="x", padx=15)
        self.url_entry = ttk.Entry(url_row, width=90)
        self.url_entry.pack(side="left", fill="x", expand=True)
        self._setup_entry_context_menu(self.url_entry)
        self.btn_paste = ttk.Button(url_row, text="지우기 + 붙여넣기", command=self.paste_clipboard_url, width=18)
        self.btn_paste.pack(side="left", padx=(8, 0), ipady=4)

        # 저장 폴더
        frame_path = ttk.Frame(self.tab_download)
        frame_path.pack(pady=8, padx=15, fill="x")
        self.lbl_folder = ttk.Label(frame_path, text="저장 폴더:")
        self.lbl_folder.pack(side="left")
        self.path_label = ttk.Label(frame_path, text=self.output_path, foreground="#0066cc")
        self.path_label.pack(side="left", padx=10)
        self.btn_folder = ttk.Button(frame_path, text="폴더 변경", command=self.change_folder)
        self.btn_folder.pack(side="left")

        # 속도 제한
        speed_frame = ttk.Frame(self.tab_download)
        speed_frame.pack(fill="x", padx=15, pady=(2, 4))
        self.lbl_speed = ttk.Label(speed_frame, text="다운로드 속도 제한:")
        self.lbl_speed.pack(side="left")
        self.speed_combo = ttk.Combobox(
            speed_frame,
            textvariable=self.speed_limit,
            values=["무제한", "256", "512", "1024", "2048", "4096", "8192"],
            width=10,
            state="normal",
        )
        self.speed_combo.pack(side="left", padx=6)
        self.lbl_speed_hint = ttk.Label(speed_frame, text="KB/s  (무제한 또는 숫자 직접 입력 가능)", foreground="#666")
        self.lbl_speed_hint.pack(side="left")

        # YouTube 로그인 (쿠키) — 봇검사 / 연령제한
        self.login_frame = ttk.LabelFrame(self.tab_download, text=self.t("login_frame"), padding=6)
        login_frame = self.login_frame
        login_frame.pack(fill="x", padx=15, pady=(4, 4))
        self.login_hint_lbl = ttk.Label(
            login_frame,
            text=self.t("login_hint"),
            foreground="#555",
            wraplength=760,
            justify="left",
        )
        self.login_hint_lbl.pack(anchor="w", pady=(0, 4))
        br = ttk.Frame(login_frame)
        br.pack(fill="x", pady=2)
        self.lbl_browser_cookies = ttk.Label(br, text=self.t("browser_cookies"))
        self.lbl_browser_cookies.pack(side="left")
        self.browser_combo = ttk.Combobox(
            br,
            values=[x[0] for x in self.BROWSER_COOKIE_CHOICES],
            width=16,
            state="readonly",
        )
        _blab = "(사용 안 함)"
        for lab, val in self.BROWSER_COOKIE_CHOICES:
            if val == (self.cookie_browser.get() or ""):
                _blab = lab
                break
        self.browser_combo.set(_blab)
        self.browser_combo.pack(side="left", padx=6)
        self.browser_combo.bind("<<ComboboxSelected>>", self._on_browser_cookie_change)
        fr = ttk.Frame(login_frame)
        fr.pack(fill="x", pady=2)
        self.lbl_cookie_file = ttk.Label(fr, text=self.t("cookie_file"))
        self.lbl_cookie_file.pack(side="left")
        ttk.Entry(fr, textvariable=self.cookie_file).pack(side="left", fill="x", expand=True, padx=6)
        self.btn_cookie_browse = ttk.Button(fr, text=self.t("cookie_browse"), command=self.browse_cookie_file)
        self.btn_cookie_browse.pack(side="left", padx=2)
        self.btn_login_reset = ttk.Button(fr, text=self.t("login_reset"), command=self.clear_cookie_settings)
        self.btn_login_reset.pack(side="left", padx=2)
        self.cookie_status_lbl = ttk.Label(
            login_frame, text=self._cookie_status_text(), foreground="#336699"
        )
        self.cookie_status_lbl.pack(anchor="w", pady=(2, 0))
        self.cookie_note_lbl = ttk.Label(
            login_frame,
            text=self.t("cookie_note"),
            foreground="#666",
            wraplength=760,
            justify="left",
        )
        self.cookie_note_lbl.pack(anchor="w", pady=(2, 0))

        self.no_playlist = tk.BooleanVar(value=True)
        self.playlist_check = ttk.Checkbutton(
            self.tab_download,
            text="단일 영상만 다운로드 (체크 해제 시 플레이리스트 전체 다운로드 활성화)",
            variable=self.no_playlist,
            command=self._on_playlist_mode_change
        )
        self.playlist_check.pack(pady=4, anchor="w", padx=15)

        self.playlist_hint = ttk.Label(
            self.tab_download,
            text="※ 현재: 단일 영상 모드 — 플레이리스트 URL이어도 첫 영상만 처리합니다.",
            foreground="#666"
        )
        self.playlist_hint.pack(anchor="w", padx=25, pady=(0, 4))

        # 버튼
        btn_frame = ttk.Frame(self.tab_download)
        btn_frame.pack(pady=10)

        self.download_btn = ttk.Button(btn_frame, text="yt-dlp 포맷 선택 후 다운로드", command=self.start_format_select)
        self.download_btn.pack(side="left", padx=4)

        self.gallery_btn = ttk.Button(btn_frame, text="gallery-dl 다운로드", command=self.start_gallery_download)
        self.gallery_btn.pack(side="left", padx=4)

        self.cancel_btn = ttk.Button(btn_frame, text="다운로드 취소", command=self.cancel_download, state="disabled")
        self.cancel_btn.pack(side="left", padx=4)

        self.info_btn = ttk.Button(btn_frame, text="정보만 보기", command=self.show_info)
        self.info_btn.pack(side="left", padx=4)

        # 진행 정보 패널 (진행바 대신 상세 텍스트 — 더 정확하고 읽기 쉬움)
        prog_frame = ttk.LabelFrame(self.tab_download, text="다운로드 진행", padding=8)
        self.progress_frame = prog_frame
        prog_frame.pack(fill="x", padx=15, pady=(4, 2))
        self.progress_detail_var = tk.StringVar(value="대기 중")
        self.progress_detail_lbl = ttk.Label(
            prog_frame, textvariable=self.progress_detail_var, font=("", 11, "bold"), wraplength=760
        )
        self.progress_detail_lbl.pack(anchor="w")
        stats = ttk.Frame(prog_frame)
        stats.pack(fill="x", pady=(6, 0))
        self.progress_percent_var = tk.StringVar(value="진행률: —")
        self.progress_speed_var = tk.StringVar(value="속도: —")
        self.progress_eta_var = tk.StringVar(value="남은 시간: —")
        self.progress_size_var = tk.StringVar(value="용량: —")
        self.progress_frag_var = tk.StringVar(value="")
        ttk.Label(stats, textvariable=self.progress_percent_var, font=("", 10)).pack(side="left", padx=(0, 18))
        ttk.Label(stats, textvariable=self.progress_speed_var, font=("", 10)).pack(side="left", padx=(0, 18))
        ttk.Label(stats, textvariable=self.progress_eta_var, font=("", 10)).pack(side="left", padx=(0, 18))
        ttk.Label(stats, textvariable=self.progress_size_var, font=("", 10)).pack(side="left", padx=(0, 18))
        ttk.Label(stats, textvariable=self.progress_frag_var, font=("", 10)).pack(side="left")

        # 로그
        self.lbl_log = ttk.Label(self.tab_download, text="로그:")
        self.lbl_log.pack(anchor="w", padx=15)
        self.log_text = scrolledtext.ScrolledText(self.tab_download, height=8, state="disabled", font=("Consolas", 9))
        self.log_text.pack(padx=15, pady=4, fill="both", expand=True)

        # ===== 탭 2: 다운로드 기록 =====
        # ===== 탭: 대기열 =====
        self.tab_queue = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_queue, text="  대기열  ")

        qtop = ttk.Frame(self.tab_queue)
        qtop.pack(fill="x", padx=12, pady=(8, 4))
        self.lbl_queue_title = ttk.Label(qtop, text="다운로드 대기열 (순차/동시 처리)", font=("", 10, "bold"))
        self.lbl_queue_title.pack(side="left")
        self.lbl_concurrent = ttk.Label(qtop, text="  동시 다운로드 수:")
        self.lbl_concurrent.pack(side="left", padx=(16, 4))
        self.concurrent_spin = ttk.Spinbox(
            qtop, from_=1, to=5, width=4, textvariable=self.max_concurrent
        )
        self.concurrent_spin.pack(side="left")

        self.qhint = ttk.Label(
            self.tab_queue,
            text="포맷 선택 후 대기열에 추가됩니다. 완료 시 팝업 없이 상태만 표시됩니다. 대기열은 다음 실행에도 보존됩니다.",
            foreground="#555"
        )
        self.qhint.pack(anchor="w", padx=12)

        # 상태별 필터 탭
        self.queue_filter = "all"
        qfilter = ttk.Frame(self.tab_queue)
        qfilter.pack(fill="x", padx=12, pady=(4, 2))
        self._queue_filter_btns = {}
        for key, label in [
            ("all", "전체"),
            ("waiting", "대기"),
            ("running", "진행"),
            ("done", "완료"),
            ("failed", "실패"),
            ("cancelled", "취소"),
        ]:
            b = ttk.Button(qfilter, text=label, width=10, command=lambda k=key: self.set_queue_filter(k))
            b.pack(side="left", padx=2)
            self._queue_filter_btns[key] = b
        self._update_queue_filter_buttons()

        # 하단 버튼 고정 (작은 창에서도 취소/재개가 보이도록)
        qbtn_wrap = ttk.Frame(self.tab_queue)
        qbtn_wrap.pack(side="bottom", fill="x", padx=12, pady=8)

        # 선택 항목 썸네일: 버튼/안내 오른쪽에 고정 크기로 배치 (목록 높이를 차지하지 않음)
        preview_box = ttk.Frame(qbtn_wrap, width=100, height=56)
        preview_box.pack(side="right", anchor="s", padx=(8, 0))
        preview_box.pack_propagate(False)
        self.queue_preview = ttk.Label(preview_box, text=self.t("preview_ph"), anchor="center",
                                       justify="center", foreground="#888", wraplength=96)
        self.queue_preview.pack(fill="both", expand=True)

        qbtn = ttk.Frame(qbtn_wrap)
        qbtn.pack(fill="x")
        self.btn_cancel_sel = ttk.Button(qbtn, text="선택 취소", command=self.cancel_queue_job, width=12)
        self.btn_resume_sel = ttk.Button(qbtn, text="선택 재개", command=self.resume_queue_selected, width=12)
        self.btn_pause_sel = ttk.Button(qbtn, text="선택 일시정지", command=self.pause_queue_selected, width=12)
        self.btn_remove_sel = ttk.Button(qbtn, text="선택 제거", command=self.remove_queue_selected, width=12)
        self.btn_clear_done = ttk.Button(qbtn, text="완료 정리", command=self.clear_completed_queue, width=10)
        self.btn_clear_fail = ttk.Button(qbtn, text="실패 정리", command=self.clear_failed_queue, width=10)
        for col, btn in enumerate((self.btn_cancel_sel, self.btn_resume_sel, self.btn_pause_sel, self.btn_remove_sel, self.btn_clear_done, self.btn_clear_fail)):
            btn.grid(row=0, column=col, sticky="ew", padx=2, pady=2)
            qbtn.columnconfigure(col, weight=1)

        ttk.Label(
            qbtn_wrap,
            text="항목을 선택한 뒤 [취소]/[재개]/[일시정지]를 사용하세요. (Ctrl/Shift로 여러 개 선택 가능)",
            foreground="#555",
        ).pack(anchor="w", pady=(4, 0))

        qtree_frame = ttk.Frame(self.tab_queue)
        qtree_frame.pack(side="top", fill="both", expand=True, padx=12, pady=6)

        self.queue_tree = ttk.Treeview(
            qtree_frame,
            columns=("status", "title", "channel", "format", "added", "started", "finished"),
            show="tree headings",
            selectmode="extended",
            height=5,
            style="Queue.Treeview",
        )
        self.queue_tree.heading("#0", text="썸네일")
        self.queue_tree.heading("status", text="상태")
        self.queue_tree.heading("title", text="제목")
        self.queue_tree.heading("channel", text="채널")
        self.queue_tree.heading("format", text="포맷")
        self.queue_tree.heading("added", text="추가 시각")
        self.queue_tree.heading("started", text="시작 시각")
        self.queue_tree.heading("finished", text="완료 시각")
        self.queue_tree.column("#0", width=70, minwidth=60, stretch=False, anchor="center")
        self.queue_tree.column("status", width=70, anchor="center")
        self.queue_tree.column("title", width=180)
        self.queue_tree.column("channel", width=100)
        self.queue_tree.column("format", width=70, anchor="center")
        self.queue_tree.column("added", width=120, anchor="center")
        self.queue_tree.column("started", width=120, anchor="center")
        self.queue_tree.column("finished", width=120, anchor="center")

        qscroll = ttk.Scrollbar(qtree_frame, orient="vertical", command=self.queue_tree.yview)
        self.queue_tree.configure(yscrollcommand=qscroll.set)
        self.queue_tree.pack(side="left", fill="both", expand=True)
        qscroll.pack(side="right", fill="y")
        self.queue_tree.bind("<<TreeviewSelect>>", self.on_queue_select)

        # 대기열 탭에도 동일 진행 정보 (목록 다음에 pack 해야 창이 작아도 목록이 유지됨)
        qprog = ttk.LabelFrame(self.tab_queue, text="현재 다운로드 진행", padding=(8, 2))
        self.queue_progress_frame = qprog
        qprog.pack(side="bottom", fill="x", padx=12, pady=4)
        self.qprogress_detail_lbl = ttk.Label(
            qprog, textvariable=self.progress_detail_var, font=("", 10, "bold"), wraplength=760
        )
        self.qprogress_detail_lbl.pack(anchor="w")
        qstats = ttk.Frame(qprog)
        qstats.pack(fill="x", pady=(1, 0))
        ttk.Label(qstats, textvariable=self.progress_percent_var, font=("", 10)).pack(side="left", padx=(0, 18))
        ttk.Label(qstats, textvariable=self.progress_speed_var, font=("", 10)).pack(side="left", padx=(0, 18))
        ttk.Label(qstats, textvariable=self.progress_eta_var, font=("", 10)).pack(side="left", padx=(0, 18))
        ttk.Label(qstats, textvariable=self.progress_size_var, font=("", 10)).pack(side="left", padx=(0, 18))
        ttk.Label(qstats, textvariable=self.progress_frag_var, font=("", 10)).pack(side="left")

        self.tab_history = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_history, text="  다운로드 기록  ")


        self.hist_hint_lbl = ttk.Label(
            self.tab_history,
            text="더블클릭 또는 [포맷 선택 후 다운로드] 버튼으로 바로 다운로드를 시작할 수 있습니다.",
            foreground="#555"
        )
        self.hist_hint_lbl.pack(pady=(10, 4), padx=15, anchor="w")

        # 버튼 영역을 먼저 아래에 고정 (작은 창에서도 잘리지 않음)
        hist_btn_wrap = ttk.Frame(self.tab_history)
        hist_btn_wrap.pack(side="bottom", fill="x", padx=10, pady=8)

        hist_btn_row1 = ttk.Frame(hist_btn_wrap)
        hist_btn_row1.pack(fill="x", pady=2)
        ttk.Button(hist_btn_row1, text="포맷 선택 후 다운로드", command=self.redownload_selected).pack(side="left", padx=3, pady=2)
        ttk.Button(hist_btn_row1, text="URL 복사", command=self.copy_selected_url).pack(side="left", padx=3, pady=2)
        ttk.Button(hist_btn_row1, text="선택 삭제", command=self.delete_selected).pack(side="left", padx=3, pady=2)
        ttk.Button(hist_btn_row1, text="전체 삭제", command=self.clear_history).pack(side="left", padx=3, pady=2)

        hist_btn_row2 = ttk.Frame(hist_btn_wrap)
        hist_btn_row2.pack(fill="x", pady=2)
        ttk.Button(hist_btn_row2, text="기록 백업", command=self.backup_history).pack(side="left", padx=3, pady=2)
        ttk.Button(hist_btn_row2, text="기록 가져오기", command=self.import_history).pack(side="left", padx=3, pady=2)

        # 목록 영역
        tree_frame = ttk.Frame(self.tab_history)
        tree_frame.pack(side="top", fill="both", expand=True, padx=15, pady=5)

        columns = ("date", "title", "channel", "url")
        self.history_tree = ttk.Treeview(
            tree_frame, columns=columns, show="tree headings",
            selectmode="extended", height=12
        )
        self.history_tree.heading("#0", text="썸네일")
        self.history_tree.heading("date", text="날짜")
        self.history_tree.heading("title", text="제목")
        self.history_tree.heading("channel", text="채널")
        self.history_tree.heading("url", text="URL")
        self.history_tree.column("#0", width=90, minwidth=80, stretch=False, anchor="center")
        self.history_tree.column("date", width=110, anchor="center", minwidth=90)
        self.history_tree.column("title", width=180, minwidth=100)
        self.history_tree.column("channel", width=120, minwidth=80)
        self.history_tree.column("url", width=220, minwidth=100)

        scrollbar = ttk.Scrollbar(tree_frame, orient="vertical", command=self.history_tree.yview)
        self.history_tree.configure(yscrollcommand=scrollbar.set)
        self.history_tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.history_tree.bind("<Double-1>", self.on_history_double_click)
        self._setup_queue_context_menu()
        self._setup_history_context_menu()

        # ===== 탭: 고급 옵션 =====
        self.tab_adv = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_adv, text="  고급 옵션  ")
        self._build_advanced_tab()

        # ===== 탭: 도움말 =====
        self.tab_help = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_help, text="  도움말 / 설치 안내  ")

        help_canvas = tk.Canvas(self.tab_help, highlightthickness=0)
        help_scroll = ttk.Scrollbar(self.tab_help, orient="vertical", command=help_canvas.yview)
        self.help_frame = ttk.Frame(help_canvas)
        help_frame = self.help_frame

        help_frame.bind(
            "<Configure>",
            lambda e: help_canvas.configure(scrollregion=help_canvas.bbox("all"))
        )
        help_canvas.create_window((0, 0), window=help_frame, anchor="nw")
        help_canvas.configure(yscrollcommand=help_scroll.set)

        help_canvas.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=5)
        help_scroll.pack(side="right", fill="y", padx=(0, 10), pady=5)

        def _on_mousewheel(event):
            help_canvas.yview_scroll(wheel_units(event), "units")
        def _bind_help(_e=None):
            for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                help_canvas.bind_all(seq, _on_mousewheel)
        def _unbind_help(_e=None):
            for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                help_canvas.unbind_all(seq)
        help_canvas.bind("<Enter>", _bind_help)
        help_frame.bind("<Enter>", _bind_help)
        self.tab_help.bind("<Enter>", _bind_help)
        self.tab_help.bind("<Leave>", _unbind_help)

        self.refresh_help_content()

    def _setup_entry_context_menu(self, entry):
        menu = tk.Menu(entry, tearoff=0)
        menu.add_command(label="잘라내기", command=lambda: entry.event_generate("<<Cut>>"))
        menu.add_command(label="복사", command=lambda: entry.event_generate("<<Copy>>"))
        menu.add_command(label="붙여넣기", command=lambda: entry.event_generate("<<Paste>>"))
        menu.add_separator()
        menu.add_command(label="모두 선택", command=lambda: entry.select_range(0, tk.END))

        def show_menu(event):
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()

        entry.bind("<Button-3>", show_menu)
        entry.bind("<Button-2>", show_menu)
        entry.bind("<Control-Button-1>", show_menu)

    # ==================== 기록 동작 ====================
    def refresh_history_tree(self):
        if not hasattr(self, "history_tree"):
            return
        for item in self.history_tree.get_children():
            self.history_tree.delete(item)
        self._history_rows = {}
        for index, entry in enumerate(list(self.history)):
            iid = f"h{index}"
            photo = self.load_thumb_image(entry.get("thumb") or "")
            vals = (
                entry.get("date", ""),
                entry.get("title", "제목 없음"),
                entry.get("channel", "") or "",
                entry.get("url", "")
            )
            if photo:
                self.history_tree.insert("", "end", iid=iid, image=photo, values=vals)
            else:
                self.history_tree.insert("", "end", iid=iid, values=vals)
            self._history_rows[iid] = entry

    def _selected_history_entries(self) -> list:
        """표의 값(열 순서/형 변환)에 의존하지 않고 원본 기록을 반환."""
        rows = self._history_rows
        return [rows[i] for i in self.history_tree.selection() if i in rows]



    def _resolve_app_path(self, path: str) -> str:
        """상대 경로면 앱 폴더 기준으로 절대 경로 변환."""
        path = (path or "").strip().strip('"').strip("'")
        if not path:
            return ""
        try:
            path = os.path.expanduser(path)
            if not os.path.isabs(path):
                path = os.path.normpath(os.path.join(getattr(self, "app_dir", get_app_dir()), path))
            else:
                path = os.path.normpath(path)
        except Exception:
            path = os.path.normpath(path)
        return path

    def open_saved_location(self, filepath=None, folder=None):
        """파일 있으면 탐색기에서 선택, 없으면 폴더 열기. 여러 후보 경로를 시도."""
        filepath = self._resolve_app_path(filepath)
        folder = self._resolve_app_path(folder)

        def _open_folder(path):
            path = os.path.normpath(path)
            if not os.path.isdir(path):
                raise FileNotFoundError(path)
            if sys.platform == "win32":
                # os.startfile 실패 시 explorer 폴백
                try:
                    os.startfile(path)
                except Exception:
                    subprocess.Popen(["explorer", path])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])

        def _reveal_file(path):
            path = os.path.normpath(path)
            if not os.path.isfile(path):
                raise FileNotFoundError(path)
            if sys.platform == "win32":
                # /select, 는 쉼표 뒤에 공백 없이 경로
                # 인자 목록으로 넘기면 공백 경로에서 따옴표 위치가 틀려짐
                subprocess.Popen(f'explorer /select,"{path}"')
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", path])
            else:
                # 리눅스: 폴더만 연 뒤 (파일 하이라이트는 DE 의존)
                subprocess.Popen(["xdg-open", os.path.dirname(path) or path])

        def _find_existing_file(fp, fd):
            if fp and os.path.isfile(fp):
                return fp
            search_dirs = []
            if fp:
                d = os.path.dirname(fp)
                if d:
                    search_dirs.append(d)
            if fd:
                search_dirs.append(fd)
            # 앱 기본 다운로드 폴더도 후보
            try:
                if getattr(self, "output_path", None):
                    search_dirs.append(self.output_path)
                downloads = os.path.join(getattr(self, "app_dir", get_app_dir()), "downloads")
                search_dirs.append(downloads)
            except Exception:
                pass
            # 중복 제거
            seen = set()
            uniq = []
            for d in search_dirs:
                dn = os.path.normcase(os.path.normpath(d)) if d else ""
                if d and dn not in seen:
                    seen.add(dn)
                    uniq.append(d)
            search_dirs = uniq

            stem = os.path.splitext(os.path.basename(fp))[0] if fp else ""
            stem_base = re.sub(r"\.f\d+$", "", stem) if stem else ""
            for d in search_dirs:
                if not d or not os.path.isdir(d):
                    continue
                try:
                    names = os.listdir(d)
                except Exception:
                    continue
                if fp and os.path.basename(fp) in names:
                    p = os.path.join(d, os.path.basename(fp))
                    if os.path.isfile(p):
                        return p
                candidates = []
                for name in names:
                    if name.endswith(".part") or name.endswith(".ytdl") or name.endswith(".temp"):
                        continue
                    low = name.lower()
                    if not any(low.endswith(ext) for ext in (
                        ".mp4", ".mkv", ".webm", ".m4a", ".mp3", ".opus", ".avi", ".mov",
                        ".flac", ".wav", ".m4v", ".ts", ".aac",
                    )):
                        continue
                    name_stem = os.path.splitext(name)[0]
                    # 이름이 비슷한 다른 파일이 선택되지 않도록 정확히 비교
                    if stem and name_stem in (stem, stem_base):
                        candidates.append(os.path.join(d, name))
                if candidates:
                    candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
                    return candidates[0]
            return None

        found = _find_existing_file(filepath, folder)
        if found:
            try:
                _reveal_file(found)
                return
            except Exception as e:
                self.log(f"[폴더 열기] 파일 선택 실패, 폴더만 시도: {e}")
                folder = os.path.dirname(found) or folder

        # 폴더 후보 목록
        folder_candidates = []
        if folder:
            folder_candidates.append(folder)
        if filepath:
            folder_candidates.append(os.path.dirname(filepath))
        if getattr(self, "output_path", None):
            folder_candidates.append(self.output_path)
        try:
            folder_candidates.append(os.path.join(getattr(self, "app_dir", get_app_dir()), "downloads"))
        except Exception:
            pass

        for fd in folder_candidates:
            fd = self._resolve_app_path(fd)
            if fd and os.path.isdir(fd):
                try:
                    _open_folder(fd)
                    if filepath and not found:
                        msg = (
                            "File not found. Opening folder only."
                            if self.lang.get() == "en"
                            else "파일이 이동되었거나 없습니다.\n폴더만 엽니다."
                        )
                        messagebox.showinfo("VSVD", msg)
                    return
                except Exception as e:
                    self.log(f"[폴더 열기] 실패 ({fd}): {e}")
                    continue

        msg = "Folder not found." if self.lang.get() == "en" else "저장 폴더를 찾을 수 없습니다."
        messagebox.showwarning("VSVD", msg)

    def open_queue_saved_location(self):
        sel = self.queue_tree.selection()
        if not sel:
            messagebox.showinfo("VSVD", "Select an item." if self.lang.get() == "en" else "항목을 선택하세요.")
            return
        with self.queue_lock:
            job = next((j for j in self.download_queue if j["id"] == sel[0]), None)
        if not job:
            return
        # folder / output_path / 앱 downloads 순으로 시도
        folder = job.get("folder") or job.get("output_path") or getattr(self, "output_path", "")
        self.open_saved_location(job.get("filepath"), folder)

    def open_history_saved_location(self):
        entries = self._selected_history_entries()
        if not entries:
            messagebox.showinfo("VSVD", "Select an item." if self.lang.get() == "en" else "항목을 선택하세요.")
            return
        entry = entries[0]
        self.open_saved_location(entry.get("filepath"), entry.get("folder") or self.output_path)

    def _setup_queue_context_menu(self):
        menu = tk.Menu(self.root, tearoff=0)
        def copy_url():
            sel = self.queue_tree.selection()
            urls = []
            with self.queue_lock:
                for jid in sel:
                    j = next((x for x in self.download_queue if x["id"] == jid), None)
                    if j and j.get("url"):
                        urls.append(j["url"])
            if urls:
                self.root.clipboard_clear()
                self.root.clipboard_append("\n".join(urls))
                self.status_var.set(f"Copied {len(urls)} URL(s)")
        menu.add_command(label="Open folder / 저장 폴더 열기", command=self.open_queue_saved_location)
        menu.add_command(label="Copy URL / URL 복사", command=copy_url)
        menu.add_separator()
        menu.add_command(label="Cancel / 취소", command=self.cancel_queue_job)
        menu.add_command(label="Pause / 일시정지", command=self.pause_queue_selected)
        menu.add_command(label="Resume / 재개", command=self.resume_queue_selected)
        menu.add_separator()
        menu.add_command(label="Remove / 제거", command=self.remove_queue_selected)
        menu.add_command(label="Clear completed / 완료 정리", command=self.clear_completed_queue)
        menu.add_command(label="Clear failed / 실패 정리", command=self.clear_failed_queue)
        def show(event):
            iid = self.queue_tree.identify_row(event.y)
            if iid and iid not in self.queue_tree.selection():
                self.queue_tree.selection_set(iid)
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
        self.queue_tree.bind("<Button-3>", show)
        self.queue_tree.bind("<Button-2>", show)
        self.queue_tree.bind("<Control-Button-1>", show)

    def _setup_history_context_menu(self):
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Open folder / 저장 폴더 열기", command=self.open_history_saved_location)
        menu.add_command(label="Copy URL / URL 복사", command=self.copy_selected_url)
        menu.add_command(label="Choose format & download / 포맷 선택 다운로드", command=self.redownload_selected)
        menu.add_separator()
        menu.add_command(label="Remove / 제거", command=self.delete_selected)
        def show(event):
            iid = self.history_tree.identify_row(event.y)
            if iid and iid not in self.history_tree.selection():
                self.history_tree.selection_set(iid)
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
        self.history_tree.bind("<Button-3>", show)
        self.history_tree.bind("<Button-2>", show)
        self.history_tree.bind("<Control-Button-1>", show)

    def on_queue_select(self, event=None):
        if not hasattr(self, "queue_tree"):
            return
        sel = self.queue_tree.selection()
        if not sel:
            return
        job_id = sel[0]
        with self.queue_lock:
            job = next((j for j in self.download_queue if j["id"] == job_id), None)
        if not job:
            return
        thumb = self._resolve_thumb(job.get("thumb") or "")
        if thumb and self.pil_ok and Image is not None and ImageTk is not None:
            try:
                with Image.open(thumb) as img:
                    img.thumbnail((96, 54))
                    photo = ImageTk.PhotoImage(img)
                self.queue_preview.configure(image=photo, text="")
                self.queue_preview.image = photo
            except Exception:
                self.queue_preview.configure(image="", text=job.get("status", ""))
        else:
            self.queue_preview.configure(image="", text=job.get("status", ""))

    def on_history_double_click(self, event):
        """더블클릭 시 URL을 넣고 바로 포맷 선택 창을 연다"""
        row = self.history_tree.identify_row(event.y)
        entry = self._history_rows.get(row)
        url = entry.get("url") if entry else ""
        if url:
            self.url_entry.delete(0, tk.END)
            self.url_entry.insert(0, url)
            self.root.clipboard_clear()
            self.root.clipboard_append(url)
            self.notebook.select(self.tab_download)
            self.start_format_select()

    def copy_selected_url(self):
        entries = self._selected_history_entries()
        if not entries:
            messagebox.showinfo("알림", "복사할 항목을 선택해주세요.")
            return
        urls = [e["url"] for e in entries if e.get("url")]
        if urls:
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(urls))
            self.status_var.set(f"{len(urls)}개 URL이 클립보드에 복사되었습니다.")

    def redownload_selected(self):
        """버튼으로 포맷 선택 후 다운로드 시작"""
        entries = self._selected_history_entries()
        if not entries:
            messagebox.showinfo("알림", "다운로드할 항목을 선택해주세요.")
            return
        url = entries[0].get("url")
        if url:
            self.url_entry.delete(0, tk.END)
            self.url_entry.insert(0, url)
            self.notebook.select(self.tab_download)
            self.start_format_select()

    def delete_selected(self):
        entries = self._selected_history_entries()
        if not entries:
            messagebox.showinfo("알림", "삭제할 항목을 선택해주세요.")
            return
        urls = {e.get("url") for e in entries}
        with self._file_lock:
            before = len(self.history)
            self.history = [h for h in self.history if h.get("url") not in urls]
            removed = before - len(self.history)
        self.save_history()
        self.refresh_history_tree()
        self.status_var.set(f"{removed}개 항목이 삭제되었습니다.")

    def clear_history(self):
        if not self.history:
            messagebox.showinfo("알림", "삭제할 기록이 없습니다.")
            return
        if messagebox.askyesno("확인", "다운로드 기록을 모두 삭제하시겠습니까?"):
            with self._file_lock:
                self.history = []
            self.save_history()
            self.refresh_history_tree()
            self.status_var.set("모든 기록이 삭제되었습니다.")

    def backup_history(self):
        """다운로드 기록을 썸네일과 함께 ZIP으로 백업"""
        if not self.history:
            messagebox.showinfo("알림", "백업할 기록이 없습니다.")
            return
        path = filedialog.asksaveasfilename(
            title="기록 백업 저장",
            defaultextension=".zip",
            filetypes=[("ZIP 백업", "*.zip"), ("JSON 파일", "*.json"), ("모든 파일", "*.*")],
            initialfile=f"vsvd_history_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        )
        if not path:
            return
        try:
            if path.lower().endswith(".json"):
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(self.history, f, ensure_ascii=False, indent=2)
            else:
                export_data = []
                with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
                    for i, entry in enumerate(self.history):
                        e = dict(entry)
                        thumb = self._resolve_thumb(e.get("thumb") or "")
                        # 앱 thumbs 폴더 안의 파일만 백업에 포함
                        if thumb and os.path.dirname(os.path.abspath(thumb)) == os.path.abspath(self.thumb_dir):
                            arc = f"thumbs/{i}_{os.path.basename(thumb)}"
                            zf.write(thumb, arc)
                            e["thumb_arc"] = arc
                        export_data.append(e)
                    zf.writestr("history.json", json.dumps(export_data, ensure_ascii=False, indent=2))
            self.status_var.set(f"기록 백업 완료: {path}")
            messagebox.showinfo("완료", f"기록이 백업되었습니다.\n(썸네일 포함)\n\n{path}")
        except Exception as e:
            messagebox.showerror("오류", f"백업 실패: {e}")

    def import_history(self):
        """백업한 기록을 가져오기 (썸네일 포함, 기존 기록에 합침)"""
        path = filedialog.askopenfilename(
            title="기록 가져오기",
            filetypes=[("ZIP/JSON", "*.zip *.json"), ("ZIP 백업", "*.zip"), ("JSON 파일", "*.json"), ("모든 파일", "*.*")]
        )
        if not path:
            return
        try:
            data = []
            if path.lower().endswith(".zip"):
                with zipfile.ZipFile(path, "r") as zf:
                    with zf.open("history.json") as hf:
                        data = json.load(hf)
                    if isinstance(data, list):
                        names = set(zf.namelist())
                        for entry in data:
                            if not isinstance(entry, dict):
                                continue
                            arc = entry.get("thumb_arc") or ""
                            if arc and arc in names:
                                safe = hashlib.md5(str(entry.get("url") or arc).encode()).hexdigest()
                                dest = os.path.join(self.thumb_dir, f"{safe}_imp.jpg")
                                with open(dest, "wb") as out:
                                    out.write(zf.read(arc))
                                entry["thumb"] = dest
            else:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)

            if not isinstance(data, list):
                messagebox.showerror("오류", "올바른 기록 파일이 아닙니다.")
                return

            imported = []
            seen = set()
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                url = entry.get("url")
                if not isinstance(url, str) or not url or url in seen:
                    continue
                seen.add(url)
                item = {k: str(entry.get(k) or "") for k in ("thumb", "channel", "filepath", "folder")}
                item["url"] = url
                item["title"] = str(entry.get("title") or "제목 없음")
                item["date"] = str(entry.get("date") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                imported.append(item)

            with self._file_lock:
                merged = imported + [h for h in self.history if h.get("url") not in seen]
                merged.sort(key=lambda h: str(h.get("date") or ""), reverse=True)
                self.history = merged[:HISTORY_LIMIT]
            added = len(imported)
            self.save_history()
            self.refresh_history_tree()
            self.status_var.set(f"기록 가져오기 완료: {added}개 항목")
            messagebox.showinfo(
                "완료",
                f"{added}개 항목을 가져왔습니다.\n"
                "목록에서 선택 후 [포맷 선택 후 다운로드] 또는 더블클릭으로 다시 받을 수 있습니다."
            )
        except Exception as e:
            messagebox.showerror("오류", f"가져오기 실패: {e}")

    def _on_playlist_mode_change(self):
        """단일/플레이리스트 모드 전환 시 안내 문구 변경"""
        single = self.no_playlist.get()
        self.playlist_hint.config(
            text=self.t("hint_single" if single else "hint_playlist"),
            foreground="#666" if single else "#0066aa",
        )

    # ==================== 기본 기능 ====================
    def log(self, message: str):
        """스레드 안전 로그. 워커 스레드에서는 메인 루프로 넘김."""
        msg = strip_ansi(message)

        def _append():
            if not hasattr(self, "log_text") or self.log_text is None:
                return
            try:
                self.log_text.config(state="normal")
                self.log_text.insert(tk.END, msg + "\n")
                # 로그가 너무 길어지면 앞부분 정리 (메모리/반응성)
                try:
                    end_idx = self.log_text.index("end-1c")
                    # line count
                    last_line = int(float(end_idx.split(".")[0]))
                    if last_line > 5000:
                        self.log_text.delete("1.0", f"{last_line - 4000}.0")
                except Exception:
                    pass
                self.log_text.see(tk.END)
                self.log_text.config(state="disabled")
            except Exception:
                pass

        try:
            if threading.current_thread() is threading.main_thread():
                _append()
            else:
                self.root.after(0, _append)
        except Exception:
            pass

    def change_folder(self):
        folder = filedialog.askdirectory(initialdir=self.output_path)
        if folder:
            self.output_path = folder
            self.path_label.config(text=self.output_path)
            self._save_settings()

    def paste_clipboard_url(self):
        """URL 입력란을 지우고 클립보드 내용을 붙여넣기"""
        try:
            clip = self.root.clipboard_get()
        except Exception:
            clip = ""
        clip = (clip or "").strip()
        self.url_entry.delete(0, tk.END)
        if clip:
            self.url_entry.insert(0, clip)
            self.status_var.set("클립보드 URL을 붙여넣었습니다.")
        else:
            self.status_var.set("클립보드가 비어 있습니다.")



    def set_downloading_state(self, downloading: bool):
        self.is_downloading = downloading
        if downloading:
            self.download_btn.config(state="disabled")
            self.gallery_btn.config(state="disabled")
            self.cancel_btn.config(state="normal")
            self.info_btn.config(state="disabled")
        else:
            self.download_btn.config(state="normal" if self.ytdlp_ok else "disabled")
            self.gallery_btn.config(state="normal" if self.gallerydl_ok else "disabled")
            self.cancel_btn.config(state="disabled")
            self.info_btn.config(state="normal" if self.ytdlp_ok else "disabled")

    def cancel_download(self):
        if not self.is_downloading:
            return
        self.cancel_flag.set()
        self.status_var.set("취소 요청 중...")
        self.log(">>> 사용자가 다운로드 취소를 요청했습니다.")
        # 출력이 없는 상태의 gallery-dl 도 바로 중단
        proc = self._gallery_proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            self.root.after(8000, lambda: proc.poll() is None and proc.kill())

    # ==================== 포맷 선택 후 다운로드 ====================
    def start_format_select(self):
        if not self.ytdlp_ok:
            messagebox.showwarning("경고", "yt-dlp가 설치되어 있지 않습니다.\n상단의 [yt-dlp 설치 / 업데이트] 버튼을 눌러 설치해주세요.")
            return
        if getattr(self, "_format_fetching", False):
            messagebox.showinfo("알림", "이미 포맷 정보를 불러오는 중입니다. 잠시만 기다려주세요.")
            return

        if self.is_downloading:
            messagebox.showinfo("알림", "진행 중인 작업(포맷 선택 창 또는 gallery-dl)을 먼저 마쳐주세요.")
            return

        url = self.url_entry.get().strip()
        if not url:
            messagebox.showwarning("경고", "URL을 입력해주세요.")
            return

        single = self.no_playlist.get()
        ydl_cls = YoutubeDL
        cancel_cls = YtdlpCancelled or DownloadCancelled
        self._format_fetching = True
        self.set_downloading_state(True)
        self.cancel_flag.clear()
        self.status_var.set("포맷 정보를 가져오는 중...")
        self.log(f"\n=== 포맷 목록 불러오기 ===\nURL: {url}")

        def run():
            try:
                state = {
                    "msgs": 0,
                    "items_done": 0,
                    "items_total": 0,
                    "phase": "시작",
                    "last": "",
                }

                def _ui_progress(phase=None, extra=""):
                    if phase:
                        state["phase"] = phase
                    total = state["items_total"]
                    done = state["items_done"]
                    if total:
                        pct = min(100.0, done * 100.0 / total)
                        pct_txt = f"{pct:.0f}%"
                        cnt_txt = f"{done}/{total}"
                    else:
                        pct = 0
                        pct_txt = "—"
                        cnt_txt = str(done) if done else "—"
                    last = state["last"][:100]
                    line = f"[파싱] {state['phase']} | 항목 {cnt_txt} | {last}"
                    if extra:
                        line = f"{line} | {extra}"

                    def apply():
                        self.status_var.set(line[:160])
                        if hasattr(self, "progress_detail_var"):
                            self.progress_detail_var.set(
                                f"파싱: {state['phase']} — {last or url[:60]}"
                            )
                        if hasattr(self, "progress_percent_var"):
                            self.progress_percent_var.set(f"진행: {pct_txt} ({cnt_txt})")
                        if hasattr(self, "progress_speed_var"):
                            self.progress_speed_var.set(f"로그: {state['msgs']}줄")
                        if hasattr(self, "progress_eta_var"):
                            self.progress_eta_var.set("단계: 목록/정보 수집")
                        if hasattr(self, "progress_size_var"):
                            self.progress_size_var.set(extra or "")
                        if hasattr(self, "progress_frag_var"):
                            self.progress_frag_var.set(
                                f"총 {total}개" if total else "총 개수 확인 중…"
                            )
                    self.root.after(0, apply)

                def _report(msg):
                    if not msg:
                        return
                    if self.cancel_flag.is_set():
                        raise cancel_cls("파싱 취소")
                    msg = strip_ansi(msg).strip()
                    if not msg:
                        return
                    state["msgs"] += 1
                    state["last"] = msg.replace("\n", " ")[:200]
                    low = msg.lower()

                    # 총 개수 / 현재 항목 파싱
                    import re as _re
                    m = _re.search(r"Downloading item\s+(\d+)\s+of\s+(\d+)", msg, _re.I)
                    if m:
                        state["items_done"] = int(m.group(1))
                        state["items_total"] = max(state["items_total"], int(m.group(2)))
                        state["phase"] = "항목 분석"
                    m2 = _re.search(r"Downloading\s+(\d+)\s+items\s+of\s+page", msg, _re.I)
                    if m2:
                        state["phase"] = f"페이지 수집 (이번 {m2.group(1)}개)"
                    m3 = _re.search(r"Playlist .*Downloading (\d+) items", msg, _re.I)
                    if m3:
                        state["items_total"] = max(state["items_total"], int(m3.group(1)))
                        state["phase"] = "플레이리스트 목록"
                    if "extracting url" in low:
                        state["phase"] = "URL 분석"
                    if "downloading webpage" in low or "downloading api" in low:
                        state["phase"] = "페이지/API 요청"
                    if "downloading json" in low:
                        state["phase"] = "메타데이터(JSON)"
                    if "tab: " in low or "channel" in low:
                        state["phase"] = "채널/탭 목록"

                    # UI 업데이트 빈도: 매 메시지 + 로그는 간헐
                    _ui_progress()
                    n = state["msgs"]
                    if n <= 8 or n % 5 == 0 or "Downloading item" in msg:
                        self.log(f"[파싱] {state['last'][:160]}")

                app_log = self.log

                class ProgressLogger:
                    def debug(self, msg):
                        # 너무 시끄러운 dump 제외
                        if not msg:
                            return
                        if msg.startswith("[debug] "):
                            return
                        _report(msg)

                    def info(self, msg):
                        _report(msg)

                    def warning(self, msg):
                        _report(msg)
                        app_log(f"[파싱 경고] {(msg or '')[:160]}")

                    def error(self, msg):
                        _report(msg)
                        app_log(f"[파싱 오류] {(msg or '')[:160]}")

                plog = ProgressLogger()

                self.root.after(0, lambda: self.status_var.set("파싱 시작…"))
                self.log("파싱을 시작합니다. 채널·플레이리스트는 목록 수집 후 상세 정보를 가져옵니다.")
                _ui_progress("준비")

                info = None
                if single:
                    # 단일 영상: 상세 포맷 바로 수집
                    state["phase"] = "단일 영상 포맷 분석"
                    _ui_progress()
                    opts = {
                        "quiet": False,
                        "no_warnings": False,
                        "skip_download": True,
                        "logger": plog,
                        "noplaylist": True,
                        "playlist_items": "1",
                    }
                    opts = self._apply_cookie_opts(opts)
                    with ydl_cls(opts) as ydl:
                        info = ydl.extract_info(url, download=False)
                    state["items_done"] = 1
                    state["items_total"] = 1
                    _ui_progress("단일 영상 완료")
                else:
                    # 1) 빠른 목록 (flat)
                    state["phase"] = "목록 수집(빠른 모드)"
                    _ui_progress()
                    opts_flat = {
                        "quiet": False,
                        "no_warnings": False,
                        "skip_download": True,
                        "logger": plog,
                        "noplaylist": False,
                        "extract_flat": True,
                        "ignoreerrors": True,
                    }
                    opts_flat = self._apply_cookie_opts(opts_flat)
                    with ydl_cls(opts_flat) as ydl:
                        info = ydl.extract_info(url, download=False)
                    if not info:
                        raise RuntimeError("정보를 가져오지 못했습니다. 로그를 확인하세요.")

                    entries = [e for e in (info.get("entries") or []) if e]
                    state["items_total"] = len(entries)
                    state["items_done"] = len(entries)
                    state["phase"] = f"목록 수집 완료 ({len(entries)}개)"
                    _ui_progress()
                    self.log(f"[파싱] 목록 {len(entries)}개 수집 완료 — 첫 영상 상세 포맷 분석…")

                    # 2) 포맷 선택용: 첫 유효 항목 상세 추출
                    first_full = None
                    for idx, e in enumerate(entries[:15]):  # 최대 몇 개까지 시도
                        if self.cancel_flag.is_set():
                            raise DownloadCancelled("파싱 취소")
                        eid = e.get("id") or ""
                        eurl = (
                            e.get("url")
                            or e.get("webpage_url")
                            or (f"https://www.youtube.com/watch?v={eid}" if eid else None)
                        )
                        if not eurl and e.get("ie_key"):
                            continue
                        if not eurl:
                            continue
                        state["phase"] = f"상세 포맷 분석 (샘플 {idx+1})"
                        state["last"] = e.get("title") or eurl
                        _ui_progress()
                        try:
                            opts_one = {
                                "quiet": False,
                                "no_warnings": False,
                                "skip_download": True,
                                "logger": plog,
                                "noplaylist": True,
                            }
                            opts_one = self._apply_cookie_opts(opts_one)
                            with ydl_cls(opts_one) as ydl:
                                first_full = ydl.extract_info(eurl, download=False)
                            if first_full and first_full.get("formats"):
                                self.log(
                                    f"[파싱] 상세 포맷 확보: {first_full.get('title','')} "
                                    f"({len(first_full.get('formats') or [])}개 포맷)"
                                )
                                break
                        except DownloadCancelled:
                            raise
                        except Exception as ee:
                            self.log(f"[파싱] 항목 상세 실패, 다음 시도: {ee}")
                            first_full = None
                            continue

                    if first_full and first_full.get("formats"):
                        info["formats"] = first_full.get("formats")
                        info["thumbnail"] = info.get("thumbnail") or first_full.get("thumbnail")
                        # 자막 정보도 첫 영상 기준
                        info["subtitles"] = first_full.get("subtitles") or info.get("subtitles")
                        info["automatic_captions"] = first_full.get("automatic_captions") or info.get("automatic_captions")
                    info["entries"] = entries

                if not info:
                    raise RuntimeError("정보를 가져오지 못했습니다. 로그를 확인하세요.")
                if self.cancel_flag.is_set():
                    raise DownloadCancelled("파싱 취소")
                title = info.get("title") or "제목 없음"
                is_pl = (info or {}).get("_type") == "playlist" or bool((info or {}).get("entries"))
                self.log(f"제목: {title}")
                if is_pl:
                    entries = [e for e in (info.get("entries") or []) if e]
                    self.log(f"플레이리스트/채널 항목 수: {len(entries)}")
                    state["phase"] = "완료"
                    state["items_done"] = len(entries)
                    state["items_total"] = len(entries)
                    _ui_progress(extra=f"항목 {len(entries)}개")
                    self.root.after(
                        0,
                        lambda n=len(entries): self.status_var.set(
                            f"파싱 완료 — 플레이리스트/채널 {n}개 항목"
                        ),
                    )
                else:
                    nfmt = len((info or {}).get("formats") or [])
                    self.log(f"사용 가능한 포맷 수: {nfmt}")
                    state["phase"] = "완료"
                    _ui_progress(extra=f"포맷 {nfmt}개")
                    self.root.after(0, lambda: self.status_var.set("포맷 정보 준비 완료"))

                self.root.after(0, lambda u=url, t=title, i=info: self.show_format_dialog(u, t, i))

            except DownloadCancelled:
                self.log("[파싱] 사용자 취소")
                self.root.after(0, lambda: self.status_var.set("파싱 취소됨"))
                self.root.after(0, lambda: self.set_downloading_state(False))
                self._format_fetching = False
            except Exception as e:
                err = str(e)
                self.log(f"[오류] {err}")
                low = err.lower()
                hint = ""
                if any(x in low for x in ("sign in", "age", "confirm your age", "private video")):
                    hint = (
                        "\n\n연령제한/비공개 영상일 수 있습니다.\n"
                        "다운로드 탭에서 YouTube에 로그인한 브라우저를 선택하거나 cookies.txt 를 지정하세요.\n"
                        "브라우저를 완전히 종료한 뒤 다시 시도하세요."
                    )
                elif any(x in low for x in ("bot", "confirm you", "http error 403", "not a bot")):
                    hint = (
                        "\n\n봇 검사에 걸린 것 같습니다.\n"
                        "로그인한 Chrome/Edge 쿠키를 사용하거나 cookies.txt 를 지정하세요."
                    )
                full_msg = err + hint
                self.root.after(0, lambda m=full_msg: messagebox.showerror("오류", m))
                self.root.after(0, lambda: self.status_var.set("포맷 정보 가져오기 실패"))
                self.root.after(0, lambda: self.set_downloading_state(False))
                self._format_fetching = False

        threading.Thread(target=run, daemon=True).start()

    def show_format_dialog(self, url, title, info):
        self._format_fetching = False
        formats = list(info.get("formats") or [])
        is_playlist = info.get("_type") == "playlist" or bool(info.get("entries"))
        playlist_title = info.get("title") or title if is_playlist else None
        thumb_url = info.get("thumbnail") or ""
        if not thumb_url and is_playlist:
            entries = info.get("entries") or []
            for e in entries:
                if e and e.get("thumbnail"):
                    thumb_url = e.get("thumbnail")
                    break

        if not formats and not is_playlist:
            messagebox.showwarning("알림", "사용 가능한 포맷을 찾을 수 없습니다.")
            self.set_downloading_state(False)
            return

        # 플레이리스트인 경우 첫 번째 항목의 포맷을 참고용으로 사용
        if is_playlist and not formats:
            entries = info.get("entries") or []
            for e in entries:
                if e and e.get("formats"):
                    formats = e.get("formats")
                    break

        dialog = tk.Toplevel(self.root)
        dialog.title(self.t("fmt_title"))
        dialog.geometry("880x640")
        dialog.minsize(640, 420)
        dialog.transient(self.root)
        # grab_set 은 바탕화면 보기 후 창이 안 올라오는 원인이 될 수 있어 사용하지 않음
        dialog.attributes("-topmost", True)
        dialog.after(200, lambda: dialog.attributes("-topmost", False))
        dialog.focus_force()
        dialog.lift()

        # 하단 버튼 영역을 먼저 확보해 창이 작아도 버튼이 잘리지 않음
        btn_frame = ttk.Frame(dialog)
        btn_frame.pack(side="bottom", fill="x", padx=10, pady=10)

        def _on_map(event):
            if event.widget is not dialog:  # 자식 위젯의 Map 은 무시
                return
            try:
                dialog.lift()
                dialog.focus_force()
            except Exception:
                pass
        dialog.bind("<Map>", _on_map)

        def _on_destroy(event):
            # 창과 함께 사라지는 캔버스의 전역 휠 바인딩 해제
            if event.widget is dialog:
                for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                    self.root.unbind_all(seq)
        dialog.bind("<Destroy>", _on_destroy)

        header = f"{'[플레이리스트] ' if is_playlist else ''}{title}"
        ttk.Label(dialog, text=header, font=("", 10, "bold"), wraplength=780).pack(pady=(10, 4), padx=10, anchor="w")
        ttk.Label(
            dialog,
            text=self.t("fmt_hint"),
            foreground="#555"
        ).pack(padx=10, anchor="w")
        ttk.Label(
            dialog,
            text="※ 목록에서 포맷을 더블클릭해도 다운로드가 시작됩니다. / Double-click a row to download.",
            foreground="#0066aa"
        ).pack(padx=10, anchor="w", pady=(2, 0))

        # 저장 경로 + 단일/일괄 모드
        opt_bar = ttk.LabelFrame(dialog, text="다운로드 옵션 / Options", padding=6)
        opt_bar.pack(fill="x", padx=10, pady=4)
        path_row = ttk.Frame(opt_bar)
        path_row.pack(fill="x", pady=2)
        ttk.Label(path_row, text="저장 경로:").pack(side="left")
        dlg_path_var = tk.StringVar(value=self.output_path)
        ttk.Entry(path_row, textvariable=dlg_path_var).pack(side="left", fill="x", expand=True, padx=6)
        def _browse_dlg_path():
            p = filedialog.askdirectory(initialdir=dlg_path_var.get() or self.output_path)
            if p:
                dlg_path_var.set(p)
        ttk.Button(path_row, text="폴더 변경", command=_browse_dlg_path).pack(side="left")

        mode_row = ttk.Frame(opt_bar)
        mode_row.pack(fill="x", pady=2)
        ttk.Label(mode_row, text="다운로드 범위:").pack(side="left")
        # True = 단일, False = 플레이리스트/일괄
        dlg_single_var = tk.BooleanVar(value=self.no_playlist.get())
        if is_playlist:
            ttk.Radiobutton(mode_row, text="단일 영상만", variable=dlg_single_var, value=True).pack(side="left", padx=8)
            ttk.Radiobutton(mode_row, text="플레이리스트/채널 일괄", variable=dlg_single_var, value=False).pack(side="left", padx=8)
        else:
            ttk.Label(mode_row, text="단일 영상", foreground="#666").pack(side="left", padx=8)
            dlg_single_var.set(True)

        desc_row = ttk.Frame(opt_bar)
        desc_row.pack(fill="x", pady=2)
        dlg_desc_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            desc_row,
            text="설명 파일(.description) 저장 / Save description file  (개별·일괄 공통)",
            variable=dlg_desc_var,
        ).pack(side="left")

        channel_name = (
            info.get("channel")
            or info.get("uploader")
            or info.get("channel_id")
            or info.get("uploader_id")
            or ""
        )

        # 탭으로 분리: 화질/포맷 | 자막 | 오디오 — 작은 창에서도 잘리지 않음
        nb = ttk.Notebook(dialog)
        nb.pack(side="top", fill="both", expand=True, padx=10, pady=6)

        tab_fmt = ttk.Frame(nb)
        tab_sub = ttk.Frame(nb)
        tab_aud = ttk.Frame(nb)
        nb.add(tab_fmt, text="  화질 / 포맷  ")
        nb.add(tab_sub, text="  자막  ")
        nb.add(tab_aud, text="  오디오 트랙  ")

        # ----- 탭1: 화질/포맷 -----
        preset_frame = ttk.LabelFrame(tab_fmt, text="코덱별 최고 화질 / 음질 일괄 선택", padding=6)
        preset_frame.pack(fill="x", padx=6, pady=6)

        presets = [
            ("best", "전체 최고 화질 (권장)"),
            ("best_avc", "AVC(H.264) 최고 화질 + 최고 음질"),
            ("best_vp9", "VP9 최고 화질 + 최고 음질"),
            ("best_av1", "AV1 최고 화질 + 최고 음질"),
            ("best_aac", "AAC 최고 음질만"),
            ("best_opus", "Opus 최고 음질만"),
            ("bestaudio", "오디오만 MP3 변환"),
            ("subs_manual_only", "일괄: 최고화질 + 수동 자막만 (자동생성 제외)"),
        ]

        self._preset_var = tk.StringVar(value="best")
        for i, (pid, label) in enumerate(presets):
            ttk.Radiobutton(preset_frame, text=label, variable=self._preset_var, value=pid).grid(
                row=i // 2, column=i % 2, sticky="w", padx=8, pady=2
            )

        pl_frame = ttk.Frame(tab_fmt)
        pl_frame.pack(fill="x", padx=6, pady=2)
        self._pl_folder_var = tk.BooleanVar(value=True)
        if is_playlist:
            ttk.Checkbutton(
                pl_frame,
                text="일괄 다운로드 시 플레이리스트 이름으로 폴더를 만들어 저장",
                variable=self._pl_folder_var
            ).pack(side="left")
            ttk.Label(pl_frame, text=f"  (폴더명: {playlist_title or title})", foreground="#666").pack(side="left")

        ttk.Label(
            tab_fmt,
            text="아래 목록에서 포맷을 고르거나, 위 프리셋을 사용하세요. 더블클릭으로도 다운로드됩니다.",
            foreground="#555"
        ).pack(anchor="w", padx=6)

        columns = ("id", "ext", "res", "fps", "vcodec", "acodec", "size", "note")
        list_frame = ttk.Frame(tab_fmt)
        list_frame.pack(side="top", fill="both", expand=True, padx=6, pady=4)
        tree = ttk.Treeview(list_frame, columns=columns, show="headings", height=12, selectmode="browse")
        headings = {
            "id": ("ID", 55),
            "ext": ("확장자", 55),
            "res": ("해상도", 90),
            "fps": ("FPS", 45),
            "vcodec": ("비디오", 85),
            "acodec": ("오디오", 85),
            "size": ("크기", 75),
            "note": ("비고", 200),
        }
        for col, (htxt, width) in headings.items():
            tree.heading(col, text=htxt)
            tree.column(col, width=width, anchor="center" if col != "note" else "w")

        shown = set()
        for f in reversed(formats or []):
            fid = str(f.get("format_id", ""))
            if not fid or fid in shown:
                continue
            vcodec = f.get("vcodec") or "none"
            acodec = f.get("acodec") or "none"
            if vcodec == "none" and acodec == "none":
                continue
            ext = f.get("ext", "?")
            height = f.get("height")
            width = f.get("width")
            res = f"{width}x{height}" if width and height else (f.get("resolution") or "-")
            fps = f.get("fps") or "-"
            size = format_filesize(f.get("filesize") or f.get("filesize_approx"))
            note = f.get("format_note") or f.get("format") or ""
            vcodec_short = vcodec.split(".")[0] if vcodec != "none" else "-"
            acodec_short = acodec.split(".")[0] if acodec != "none" else "-"
            tree.insert("", "end", iid=fid, values=(
                fid, ext, res, fps, vcodec_short, acodec_short, size, note
            ))
            shown.add(fid)

        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # ----- 탭2: 자막 (스크롤) -----
        sub_manual = info.get("subtitles") or {}
        sub_auto = info.get("automatic_captions") or {}
        if not sub_manual and not sub_auto and is_playlist:
            for e in (info.get("entries") or []):
                if not e:
                    continue
                sub_manual = e.get("subtitles") or {}
                sub_auto = e.get("automatic_captions") or {}
                if sub_manual or sub_auto:
                    break

        sub_canvas = tk.Canvas(tab_sub, highlightthickness=0)
        sub_scroll = ttk.Scrollbar(tab_sub, orient="vertical", command=sub_canvas.yview)
        sub_inner = ttk.Frame(sub_canvas)
        sub_inner.bind("<Configure>", lambda e: sub_canvas.configure(scrollregion=sub_canvas.bbox("all")))
        sub_win = sub_canvas.create_window((0, 0), window=sub_inner, anchor="nw")
        sub_canvas.bind("<Configure>", lambda e: sub_canvas.itemconfig(sub_win, width=e.width))
        sub_canvas.configure(yscrollcommand=sub_scroll.set)
        sub_canvas.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        sub_scroll.pack(side="right", fill="y")

        def _sub_wheel(event):
            sub_canvas.yview_scroll(wheel_units(event), "units")
            return "break"
        def _bind_sub(_e=None):
            sub_canvas.bind_all("<MouseWheel>", _sub_wheel)
            sub_canvas.bind_all("<Button-4>", _sub_wheel)
            sub_canvas.bind_all("<Button-5>", _sub_wheel)
        def _unbind_sub(_e=None):
            sub_canvas.unbind_all("<MouseWheel>")
            sub_canvas.unbind_all("<Button-4>")
            sub_canvas.unbind_all("<Button-5>")
        sub_canvas.bind("<Enter>", _bind_sub)
        sub_canvas.bind("<Leave>", _unbind_sub)
        sub_inner.bind("<Enter>", _bind_sub)
        tab_sub.bind("<Enter>", _bind_sub)
        tab_sub.bind("<Leave>", _unbind_sub)

        self._sub_vars = {}
        self._sub_auto_var = tk.BooleanVar(value=False)
        self._sub_all_var = tk.BooleanVar(value=False)
        self._sub_only_var = tk.BooleanVar(value=False)

        def _toggle_all_subs():
            val = self._sub_all_var.get()
            for v in self._sub_vars.values():
                v.set(val)

        ttk.Label(sub_inner, text="필요한 자막만 선택하거나 전체를 선택하세요.", foreground="#555").pack(anchor="w", padx=8, pady=4)
        ttk.Checkbutton(
            sub_inner,
            text="★ 수동 자막만 함께 받기 (자동생성 자막 제외)",
            variable=self._sub_only_var,
        ).pack(anchor="w", padx=8, pady=(0, 2))
        ttk.Label(
            sub_inner,
            text="  → 영상/오디오는 그대로 받고, 자막은 수동(공식) 자막만 저장합니다. 자동생성은 받지 않습니다.",
            foreground="#0066aa",
        ).pack(anchor="w", padx=8, pady=(0, 6))
        ttk.Checkbutton(sub_inner, text="모든 수동 자막 선택 / All manual subs", variable=self._sub_all_var, command=_toggle_all_subs).pack(anchor="w", padx=8)
        ttk.Checkbutton(sub_inner, text="자동생성 자막 포함 / Include auto-generated", variable=self._sub_auto_var).pack(anchor="w", padx=8)
        langs = sorted(set(list(sub_manual.keys()) + list(sub_auto.keys())))
        if not langs:
            ttk.Label(sub_inner, text="(이 영상에서 자막 정보를 찾지 못했습니다)", foreground="#888").pack(anchor="w", padx=8, pady=8)
        else:
            sub_list = ttk.Frame(sub_inner)
            sub_list.pack(fill="x", padx=8, pady=6)
            for i, lang in enumerate(langs):
                kinds = []
                if lang in sub_manual:
                    kinds.append("manual")
                if lang in sub_auto:
                    kinds.append("auto")
                var = tk.BooleanVar(value=False)
                self._sub_vars[lang] = var
                ttk.Checkbutton(sub_list, text=f"{lang} ({', '.join(kinds)})", variable=var).grid(
                    row=i // 3, column=i % 3, sticky="w", padx=6, pady=2
                )

        # ----- 탭3: 오디오 트랙 (스크롤) -----
        audio_only = []
        for f in formats:
            if not f:
                continue
            vc = (f.get("vcodec") or "none")
            ac = (f.get("acodec") or "none")
            if vc in ("none", None) and ac not in ("none", None) and f.get("format_id"):
                audio_only.append(f)

        aud_canvas = tk.Canvas(tab_aud, highlightthickness=0)
        aud_scroll = ttk.Scrollbar(tab_aud, orient="vertical", command=aud_canvas.yview)
        aud_inner = ttk.Frame(aud_canvas)
        aud_inner.bind("<Configure>", lambda e: aud_canvas.configure(scrollregion=aud_canvas.bbox("all")))
        aud_win = aud_canvas.create_window((0, 0), window=aud_inner, anchor="nw")
        aud_canvas.bind("<Configure>", lambda e: aud_canvas.itemconfig(aud_win, width=e.width))
        aud_canvas.configure(yscrollcommand=aud_scroll.set)
        aud_canvas.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        aud_scroll.pack(side="right", fill="y")
        def _aud_wheel(event):
            aud_canvas.yview_scroll(wheel_units(event), "units")
            return "break"
        def _bind_aud(_e=None):
            aud_canvas.bind_all("<MouseWheel>", _aud_wheel)
            aud_canvas.bind_all("<Button-4>", _aud_wheel)
            aud_canvas.bind_all("<Button-5>", _aud_wheel)
        def _unbind_aud(_e=None):
            aud_canvas.unbind_all("<MouseWheel>")
            aud_canvas.unbind_all("<Button-4>")
            aud_canvas.unbind_all("<Button-5>")
        aud_canvas.bind("<Enter>", _bind_aud)
        tab_aud.bind("<Enter>", _bind_aud)
        tab_aud.bind("<Leave>", _unbind_aud)

        self._audio_vars = {}
        self._audio_all_var = tk.BooleanVar(value=False)

        def _toggle_all_audio():
            val = self._audio_all_var.get()
            for v in self._audio_vars.values():
                v.set(val)

        ttk.Label(aud_inner, text="메인 영상과 별도로 받을 추가 오디오 트랙을 선택하세요.", foreground="#555").pack(anchor="w", padx=8, pady=4)
        ttk.Checkbutton(aud_inner, text="나열된 오디오 트랙 모두 / Select all listed", variable=self._audio_all_var, command=_toggle_all_audio).pack(anchor="w", padx=8)
        if not audio_only:
            ttk.Label(aud_inner, text="(별도 오디오 전용 트랙이 없거나 목록에 표시되지 않습니다)", foreground="#888").pack(anchor="w", padx=8, pady=8)
        else:
            arow = ttk.Frame(aud_inner)
            arow.pack(fill="x", padx=8, pady=6)
            for i, f in enumerate(audio_only[:40]):
                fid = str(f.get("format_id"))
                lang = f.get("language") or f.get("format_note") or ""
                abr = f.get("abr") or ""
                ac = (f.get("acodec") or "")[:12]
                label = f"{fid} | {ac} | {abr}kbps | {lang}"
                var = tk.BooleanVar(value=False)
                self._audio_vars[fid] = var
                ttk.Checkbutton(arow, text=label, variable=var).grid(row=i // 2, column=i % 2, sticky="w", padx=4, pady=1)
        ttk.Label(aud_inner, text="※ 체크한 오디오는 추가 파일로 저장됩니다.", foreground="#666").pack(anchor="w", padx=8, pady=4)

        def _collect_sub_audio():
            if self._sub_all_var.get():
                manual = sorted(k for k in sub_manual if k != "live_chat")
                sub_langs = manual if (manual and not is_playlist) else ["all"]
            else:
                sub_langs = [lang for lang, v in self._sub_vars.items() if v.get()]
            write_auto = self._sub_auto_var.get()
            extra_audio = [fid for fid, v in self._audio_vars.items() if v.get()]
            subs_only = self._sub_only_var.get() or (self._preset_var.get() == "subs_manual_only")
            # 수동 자막만 모드: 기본으로 자동생성 제외. (자동생성 포함 체크 시에만 예외)
            if self._sub_only_var.get() or self._preset_var.get() == "subs_manual_only":
                if not self._sub_auto_var.get():
                    write_auto = False
            if subs_only and not sub_langs:
                sub_langs = ["all"]
            return sub_langs, write_auto, extra_audio, subs_only

        def on_download():
            format_id = self._preset_var.get()
            sel = tree.selection()
            if sel and sel[0] not in ("",):
                format_id = sel[0]
            playlist_mode_on = is_playlist and (not dlg_single_var.get())
            use_pl_folder = playlist_mode_on and self._pl_folder_var.get()
            pl_name = (playlist_title or title) if use_pl_folder else None
            sub_langs, write_auto, extra_audio, subs_only = _collect_sub_audio()
            # 자막 탭 ★ 옵션은 포맷을 바꾸지 않음 — 선택한 영상/오디오 + 수동 자막만
            out_path = (dlg_path_var.get() or "").strip() or self.output_path
            if out_path != self.output_path:
                self.output_path = out_path
                try:
                    if hasattr(self, "path_label"):
                        self.path_label.config(text=out_path)
                except Exception:
                    pass
            dialog.destroy()
            self.do_download(
                url, title, format_id, playlist_folder=pl_name, is_playlist=playlist_mode_on,
                thumb_url=thumb_url, sub_langs=sub_langs, write_auto_subs=write_auto,
                extra_audio_ids=extra_audio, subs_only=subs_only,
                channel=channel_name, output_path=out_path,
                write_description=dlg_desc_var.get(),
            )

        def on_download_preset():
            format_id = self._preset_var.get()
            # 대화상자에서 선택한 단일/일괄 우선
            playlist_mode_on = is_playlist and (not dlg_single_var.get())
            use_pl_folder = playlist_mode_on and self._pl_folder_var.get()
            pl_name = (playlist_title or title) if use_pl_folder else None
            sub_langs, write_auto, extra_audio, subs_only = _collect_sub_audio()
            if format_id == "subs_manual_only":
                subs_only = True
                if not sub_langs:
                    sub_langs = ["all"]
            out_path = (dlg_path_var.get() or "").strip() or self.output_path
            if out_path != self.output_path:
                self.output_path = out_path
                try:
                    if hasattr(self, "path_label"):
                        self.path_label.config(text=out_path)
                except Exception:
                    pass
            dialog.destroy()
            self.do_download(
                url, title, format_id, playlist_folder=pl_name, is_playlist=playlist_mode_on,
                thumb_url=thumb_url, sub_langs=sub_langs, write_auto_subs=write_auto,
                extra_audio_ids=extra_audio, subs_only=subs_only,
                channel=channel_name, output_path=out_path,
                write_description=dlg_desc_var.get(),
            )

        def on_cancel_dialog():
            dialog.destroy()
            self.set_downloading_state(False)
            self.status_var.set("준비됨")

        def on_double_click(event):
            on_download()

        tree.bind("<Double-1>", on_double_click)


        # 하단 버튼 (위에서 미리 pack 된 btn_frame 사용)
        ttk.Button(btn_frame, text="취소", command=on_cancel_dialog).pack(side="right", padx=4)
        ttk.Button(btn_frame, text="목록에서 선택한 포맷으로 다운로드", command=on_download).pack(side="right", padx=4)
        ttk.Button(btn_frame, text="선택한 프리셋으로 다운로드", command=on_download_preset).pack(side="right", padx=4)

        dialog.protocol("WM_DELETE_WINDOW", on_cancel_dialog)
        self.root.wait_window(dialog)

    def do_download(self, url, title, format_id, playlist_folder=None, is_playlist=False, thumb_url=None,
                    sub_langs=None, write_auto_subs=False, extra_audio_ids=None, subs_only=False,
                    channel=None, output_path=None, write_description=False):
        """즉시 다운로드 대신 대기열에 추가 (팝업 없이 상태 표시)"""
        if not self.ytdlp_ok:
            messagebox.showwarning("경고", "yt-dlp가 설치되어 있지 않습니다.")
            self.set_downloading_state(False)
            return
        self.enqueue_download(
            url=url,
            title=title,
            format_id=format_id,
            playlist_folder=playlist_folder,
            is_playlist=is_playlist,
            thumb_url=thumb_url,
            sub_langs=sub_langs,
            write_auto_subs=write_auto_subs,
            extra_audio_ids=extra_audio_ids,
            subs_only=subs_only,
            channel=channel,
            output_path=output_path,
            write_description=write_description,
        )
        self.set_downloading_state(False)
        # 대기열 탭으로 이동
        try:
            self.notebook.select(self.tab_queue)
        except Exception:
            pass


    def show_info(self):
        if not self.ytdlp_ok:
            messagebox.showwarning("경고", "yt-dlp가 설치되어 있지 않습니다.")
            return
        if self.is_downloading:
            messagebox.showinfo("알림", "다운로드 중에는 정보를 볼 수 없습니다.")
            return

        url = self.url_entry.get().strip()
        if not url:
            messagebox.showwarning("경고", "URL을 입력해주세요.")
            return

        self.log(f"\n=== 정보 가져오는 중 ===\nURL: {url}")

        single = self.no_playlist.get()

        def run():
            try:
                opts = {"quiet": True, "no_warnings": True, "skip_download": True}
                if single:
                    opts["noplaylist"] = True
                    opts["playlist_items"] = "1"
                opts = self._apply_cookie_opts(opts)
                with YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)

                if not info:
                    raise RuntimeError("정보를 가져오지 못했습니다.")
                title = info.get("title", "제목 없음")
                uploader = info.get("uploader") or info.get("channel", "알 수 없음")
                duration = info.get("duration")
                view_count = info.get("view_count")

                self.log(f"제목     : {title}")
                self.log(f"업로더   : {uploader}")
                if duration:
                    mins, secs = divmod(int(duration), 60)
                    self.log(f"길이     : {mins}분 {secs}초")
                if view_count is not None:
                    self.log(f"조회수   : {view_count:,}")
                self.log(f"포맷 수  : {len(info.get('formats') or [])}")
                self.root.after(0, lambda: self.status_var.set("정보 확인 완료"))
            except Exception as e:
                self.log(f"[오류] 정보 가져오기 실패: {str(e)}")
                self.root.after(0, lambda: self.status_var.set("정보 가져오기 실패"))

        threading.Thread(target=run, daemon=True).start()

    # ==================== 설치 / 업데이트 ====================
    def _build_advanced_tab(self):
        """설치/업데이트 명령어 편집 및 저장 (스크롤 가능)"""
        outer = ttk.Frame(self.tab_adv)
        outer.pack(fill="both", expand=True)

        canvas = tk.Canvas(outer, highlightthickness=0)
        scrollbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        wrap = ttk.Frame(canvas)

        wrap.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
        )
        canvas_window = canvas.create_window((0, 0), window=wrap, anchor="nw")

        def _on_canvas_configure(event):
            canvas.itemconfig(canvas_window, width=event.width)
        canvas.bind("<Configure>", _on_canvas_configure)
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        def _on_mousewheel(event):
            canvas.yview_scroll(wheel_units(event), "units")
            return "break"

        def _bind_mousewheel_recursive(widget):
            widget.bind("<MouseWheel>", _on_mousewheel)
            widget.bind("<Button-4>", _on_mousewheel)
            widget.bind("<Button-5>", _on_mousewheel)
            for child in widget.winfo_children():
                _bind_mousewheel_recursive(child)

        def _bind_adv(_event=None):
            canvas.bind_all("<MouseWheel>", _on_mousewheel)
            canvas.bind_all("<Button-4>", _on_mousewheel)
            canvas.bind_all("<Button-5>", _on_mousewheel)

        def _unbind_adv(_event=None):
            canvas.unbind_all("<MouseWheel>")
            canvas.unbind_all("<Button-4>")
            canvas.unbind_all("<Button-5>")

        canvas.bind("<Enter>", _bind_adv)
        canvas.bind("<Leave>", _unbind_adv)
        wrap.bind("<Enter>", _bind_adv)
        self.tab_adv.bind("<Enter>", _bind_adv)
        self.tab_adv.bind("<Leave>", _unbind_adv)
        self.root.after(100, lambda: _bind_mousewheel_recursive(wrap))

        ttk.Label(
            wrap,
            text="VSVD — Advanced",
            font=("", 12, "bold"),
        ).pack(anchor="w", pady=(8, 6), padx=12)

        ttk.Label(
            wrap,
            text="설치·업데이트에 사용하는 명령을 수정할 수 있습니다. 저장하면 다음에 그대로 사용됩니다.\n"
                 "Edit install/update commands below. Saved commands are used on next install.",
            foreground="#555",
            justify="left",
        ).pack(anchor="w", pady=(0, 8), padx=12)


        self._cmd_vars = {}
        self._cmd_entries = {}
        items = [
            ("ytdlp", "yt-dlp", INSTALL_REFS["ytdlp"]),
            ("gallerydl", "gallery-dl", INSTALL_REFS["gallerydl"]),
            ("pillow", "Pillow", INSTALL_REFS["pillow"]),
            ("ffmpeg_win", "ffmpeg (Windows winget)", INSTALL_REFS["ffmpeg_win"]),
        ]

        for key, label, ref in items:
            box = ttk.LabelFrame(wrap, text=label, padding=6)
            box.pack(fill="x", pady=4, padx=12)
            ttk.Label(box, text=f"참고 / Ref: {ref}", foreground="#336699").pack(anchor="w")
            row = ttk.Frame(box)
            row.pack(fill="x", pady=2)
            ttk.Label(row, text="명령 / Command:").pack(side="left")
            cmd_list = self.install_cmds.get(key) or DEFAULT_INSTALL_CMDS.get(key, [])
            var = tk.StringVar(value=join_command(cmd_list))
            self._cmd_vars[key] = var
            ent = ttk.Entry(row, textvariable=var)
            ent.pack(side="left", fill="x", expand=True, padx=6)
            self._cmd_entries[key] = ent
            ttk.Button(row, text="기본값", command=lambda k=key: self._reset_install_cmd(k)).pack(side="left")

        ttk.Separator(wrap, orient="horizontal").pack(fill="x", pady=10, padx=12)
        ttk.Label(
            wrap,
            text="실행 명령 (다운로드 시) / Run commands — 자리표시자: {python} {packages} {url} {outdir}",
            font=("", 10, "bold"),
        ).pack(anchor="w", padx=12)
        self._run_vars = {}
        for key, label in [("gallerydl", "gallery-dl run")]:
            box = ttk.LabelFrame(wrap, text=label, padding=4)
            box.pack(fill="x", pady=3, padx=12)
            cmd = self.run_cmds.get(key) or DEFAULT_RUN_CMDS.get(key, [])
            var = tk.StringVar(value=join_command(cmd))
            self._run_vars[key] = var
            ttk.Entry(box, textvariable=var).pack(fill="x", padx=4, pady=2)

        btnrow = ttk.Frame(wrap)
        btnrow.pack(fill="x", pady=10, padx=12)
        ttk.Button(btnrow, text="명령 저장 / Save commands", command=self._save_install_cmds).pack(side="left", padx=4)
        ttk.Button(btnrow, text="모두 기본값으로 / Reset all", command=self._reset_all_install_cmds).pack(side="left", padx=4)
        ttk.Button(btnrow, text="설정 파일 위치 열기", command=self._open_settings_folder).pack(side="left", padx=4)

        ttk.Label(
            wrap,
            text="팁: Python 모듈 설치는 `python -m pip install -U 패키지이름` 형식입니다.",
            foreground="#666",
            justify="left",
        ).pack(anchor="w", pady=6, padx=12)
        ttk.Label(wrap, text=f"설정 파일: {self.settings_file}", foreground="#888").pack(anchor="w", padx=12, pady=(0, 16))

    def _cmd_list_from_text(self, text: str):
        return split_command(text)

    def _reset_install_cmd(self, key):
        if key in self._cmd_vars:
            self._cmd_vars[key].set(join_command(DEFAULT_INSTALL_CMDS.get(key, [])))

    def _reset_all_install_cmds(self):
        for k in DEFAULT_INSTALL_CMDS:
            self._reset_install_cmd(k)
        self.status_var.set("설치 명령을 기본값으로 되돌렸습니다. 저장을 눌러 적용하세요.")

    def _save_install_cmds(self):
        def parse(variables, kind):
            result = {}
            for key, var in variables.items():
                try:
                    parts = self._cmd_list_from_text(var.get())
                except ValueError as e:
                    messagebox.showwarning("경고", f"{key} {kind} 오류: {e}")
                    return None
                if not parts:
                    messagebox.showwarning("경고", f"{key} {kind}이 비어 있습니다.")
                    return None
                if key != "ffmpeg_win" and parts[0] in ("python", "python3", sys.executable):
                    parts[0] = "{python}"
                result[key] = parts
            return result

        # 모두 확인한 뒤에 반영
        install = parse(self._cmd_vars, "명령")
        if install is None:
            return
        run = parse(getattr(self, "_run_vars", {}), "실행 명령")
        if run is None:
            return
        self.install_cmds.update(install)
        self.run_cmds.update(run)
        self._save_settings()
        messagebox.showinfo("저장됨", "설치/실행 명령이 저장되었습니다.")
        self.status_var.set("고급 옵션 저장 완료")

    def _open_path(self, folder: str):
        try:
            os.makedirs(folder, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(folder)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
        except Exception:
            messagebox.showinfo("위치", folder)

    def _open_settings_folder(self):
        folder = os.path.dirname(self.settings_file) or os.path.expanduser("~")
        self._open_path(folder)

    def recheck_deps(self):
        ensure_local_packages_path()
        self.ytdlp_ok = try_import_ytdlp()
        self.ffmpeg_ok = self.check_ffmpeg()
        self.gallerydl_ok = check_gallery_dl()
        self.pil_ok = try_import_pillow()
        self._refresh_deno_state()
        self.update_dep_status()
        self._log_js_runtime_hint()
        self.status_var.set("의존성 상태를 다시 확인했습니다.")
        self.log(
            f"경로: {get_local_packages_dir()}\n"
            f"yt-dlp: {'설치됨' if self.ytdlp_ok else '없음'}  |  "
            f"ffmpeg: {'설치됨' if self.ffmpeg_ok else '없음'}  |  "
            f"gallery-dl: {'설치됨' if self.gallerydl_ok else '없음'}  |  "
            f"Pillow: {'설치됨' if self.pil_ok else '없음'}  |  "
            f"Deno: {'사용 가능' if self.deno_ok else '없음/구버전'}"
        )

    def _python_for_pip(self):
        """pip 설치에 쓸 Python 경로. 더블클릭(pythonw)이어도 같은 환경의 python.exe 사용."""
        frozen = bool(globals().get("__compiled__") or getattr(sys, "frozen", False))
        if not frozen:
            py = _pip_python_executable()
            if py and os.path.isfile(py):
                return py
            if sys.executable and os.path.isfile(sys.executable):
                return sys.executable
        # 동결(exe) 또는 경로 이상 시 PATH 탐색
        candidates = []
        for name in ("python", "python3", "py"):
            p = shutil.which(name)
            if p and p not in candidates:
                candidates.append(p)
        for p in candidates:
            try:
                r = subprocess.run(
                    [p, "-c", "import sys; print(sys.executable)"],
                    capture_output=True, text=True, timeout=10,
                    encoding="utf-8", errors="replace",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if r.returncode == 0 and (r.stdout or "").strip():
                    return p
            except Exception:
                continue
        if candidates:
            return candidates[0]
        # exe 배포본의 sys.executable 은 앱 자신이므로 사용하지 않음
        return "python" if frozen else (sys.executable or "python")

    def _verify_package_import(self, package: str, py: str) -> tuple:
        """로컬 packages 경로를 포함해 import 가능한지 확인. (ok, detail)"""
        mod = {"yt-dlp": "yt_dlp", "gallery-dl": "gallery_dl", "Pillow": "PIL"}.get(
            package, package.replace("-", "_")
        )
        pkg_dir = get_local_packages_dir()
        # 자식 프로세스에도 로컬 packages 를 path 맨 앞에 넣음
        code = (
            "import sys; "
            f"sys.path.insert(0, {pkg_dir!r}); "
            f"import {mod}; print('OK')"
        )
        env = os.environ.copy()
        prev = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = pkg_dir + (os.pathsep + prev if prev else "")
        try:
            r = subprocess.run(
                [py, "-c", code],
                capture_output=True, text=True, timeout=30,
                encoding="utf-8", errors="replace",
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            out = ((r.stdout or "") + (r.stderr or "")).strip()
            if r.returncode == 0 and "OK" in out:
                return True, out
            return False, out or f"exit {r.returncode}"
        except Exception as e:
            return False, str(e)

    def _expand_install_cmd(self, parts, py, packages_dir):
        """자리표시자 치환: {python} {packages}. 첫 토큰이 인터프리터면 py 로 통일."""
        out = []
        for i, p in enumerate(parts):
            s = str(p)
            s = s.replace("{python}", py).replace("{packages}", packages_dir)
            if i == 0:
                base = os.path.basename(s).lower()
                if s in ("python", "python3", "py") or base.startswith("python"):
                    out.append(py)
                    continue
            out.append(s)
        return out

    def _run_pip_install(self, package: str, label: str, on_success=None, verify_import=True):
        """앱 폴더/packages 에 pip --target 설치. import 검증 후에만 성공 처리."""
        self.status_var.set(f"{label} 설치/업데이트 중...")
        packages_dir = ensure_local_packages_path()
        self.log(f"\n=== {label} 설치/업데이트 시작 ===")
        self.log(f"현재 앱 Python: {sys.executable}")
        self.log(f"설치 위치(앱 폴더): {packages_dir}")

        def run():
            ok = False
            err_msg = ""
            py = self._python_for_pip()
            try:
                os.makedirs(packages_dir, exist_ok=True)
                key = (
                    "ytdlp" if package == "yt-dlp" else
                    "gallerydl" if package == "gallery-dl" else
                    "pillow" if package.lower() == "pillow" else package
                )
                stored = list(self.install_cmds.get(key) or DEFAULT_INSTALL_CMDS.get(key) or [])
                # YouTube 용 챌린지 해석 스크립트(yt-dlp-ejs)는 default 추가 항목에 포함
                spec = "yt-dlp[default]" if package == "yt-dlp" else package
                if stored:
                    cmd = self._expand_install_cmd(stored, py, packages_dir)
                    cmd = [spec if c == package else c for c in cmd]
                else:
                    cmd = [py, "-m", "pip", "install", "-U", "--target", packages_dir, spec]

                # --target 이 명령에 없으면 강제 삽입 (시스템/유저 사이트에 깔리는 것 방지)
                if "--target" not in cmd and "-t" not in cmd:
                    insert_at = len(cmd)
                    for i, c in enumerate(cmd):
                        if c == "install":
                            insert_at = i + 1
                            break
                    cmd[insert_at:insert_at] = ["--target", packages_dir]
                # --target 값이 비어 있거나 자리표시자 미치환이면 교정
                for i, c in enumerate(cmd):
                    if c in ("--target", "-t") and i + 1 < len(cmd):
                        if not cmd[i + 1] or "{packages}" in str(cmd[i + 1]):
                            cmd[i + 1] = packages_dir
                if "-U" not in cmd and "--upgrade" not in cmd:
                    cmd.append("--upgrade")
                # 패키지명 누락 방지 (경로 조각과 혼동되지 않게 정확히 비교)
                if spec not in cmd:
                    cmd.append(spec)

                # 항상 동일 target 으로만 설치 (시스템 사이트 폴백 없음)
                attempts = [
                    cmd,
                    [py, "-m", "pip", "install", "--upgrade", "--target", packages_dir, spec],
                ]

                last_output = ""
                pip_ok = False
                for attempt in attempts:
                    self.log("명령: " + " ".join(str(c) for c in attempt))
                    result = subprocess.run(
                        attempt,
                        capture_output=True,
                        text=True,
                        timeout=300,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    last_output = (result.stdout or "") + (result.stderr or "")
                    if last_output:
                        self.log(last_output[-1500:] if len(last_output) > 1500 else last_output)
                    if result.returncode == 0:
                        pip_ok = True
                        break
                    self.log(f"[안내] 종료 코드 {result.returncode}, 재시도...")

                ensure_local_packages_path()

                if not pip_ok:
                    err_msg = (
                        f"pip 설치 실패\n"
                        f"사용 Python: {py}\n"
                        f"설치 위치: {packages_dir}\n"
                        f"터미널에서 직접 실행:\n"
                        f'"{py}" -m pip install -U --target "{packages_dir}" "{spec}"'
                    )
                else:
                    v_ok, detail = self._verify_package_import(package, py)
                    self.log(f"import 검증 ({package}): {'성공' if v_ok else '실패'} {detail}")
                    # 현재 프로세스에서도 바로 import 시도
                    if package == "yt-dlp":
                        ok = try_import_ytdlp() or v_ok
                    elif package == "gallery-dl":
                        ok = check_gallery_dl() or v_ok
                    elif package.lower() == "pillow":
                        ok = v_ok
                    else:
                        ok = v_ok
                    if not ok:
                        err_msg = (
                            f"설치 파일은 복사됐지만 import 에 실패했습니다.\n"
                            f"위치: {packages_dir}\n"
                            f"상세: {detail}"
                        )
            except FileNotFoundError as e:
                err_msg = f"Python/pip 을 찾을 수 없습니다.\n{e}"
                self.log(f"[오류] {err_msg}")
            except subprocess.TimeoutExpired:
                err_msg = "설치 시간이 초과되었습니다 (5분)."
                self.log(f"[오류] {err_msg}")
            except Exception as e:
                err_msg = str(e)
                self.log(f"[오류] {err_msg}")

            def finish():
                if ok:
                    if on_success:
                        on_success()
                    if package == "yt-dlp" and not try_import_ytdlp():
                        self.ytdlp_ok = False
                        self.update_dep_status()
                        self.log("=== yt-dlp: 설치 후 앱 import 실패 ===")
                        self.status_var.set("yt-dlp import 실패")
                        messagebox.showwarning(
                            "설치 확인 실패",
                            "패키지는 앱 폴더에 설치됐지만 불러오지 못했습니다.\n\n"
                            f"폴더:\n{packages_dir}\n\n"
                            "앱을 종료 후 다시 실행해 보세요."
                        )
                        return
                    self.log(f"=== {label} 설치/업데이트 성공 → {packages_dir} ===")
                    self.status_var.set(f"{label} 준비 완료")
                    messagebox.showinfo(
                        "완료",
                        f"{label} 설치/업데이트 완료\n\n위치:\n{packages_dir}"
                    )
                else:
                    self.status_var.set(f"{label} 설치 실패")
                    messagebox.showerror("오류", err_msg or f"{label} 설치에 실패했습니다.")

            self.root.after(0, finish)

        threading.Thread(target=run, daemon=True).start()

    def install_or_update_ytdlp(self):
        def on_ok():
            try:
                _bootstrap_runtime()
            except Exception:
                pass
            self.ytdlp_ok = try_import_ytdlp()
            self.update_dep_status()
            self.log(f"yt-dlp import: {'성공' if self.ytdlp_ok else '실패'}")
            self.log(f"Python: {sys.executable}")
            self.log(f"pip용 Python: {self._python_for_pip()}")
        self._run_pip_install("yt-dlp", "yt-dlp", on_success=on_ok)

    def install_or_update_deno(self):
        """공식 PyPI 패키지(deno)를 받아 (앱 폴더)/tools/deno 에 실행 파일만 설치/교체."""
        if self._deno_installing:
            return
        if self.active_jobs or self.is_downloading:
            messagebox.showinfo("알림", "다운로드·분석이 끝난 뒤에 Deno를 설치/업데이트하세요.")
            return
        self._deno_installing = True
        self.btn_inst_deno.config(state="disabled")
        self.status_var.set("Deno 설치/업데이트 중... (수십 MB, 잠시 기다려주세요)")
        target = get_deno_dir()
        self.log(f"\n=== Deno 설치/업데이트 시작 ===\n설치 위치: {target}")

        def finish(error):
            self._deno_installing = False
            self.btn_inst_deno.config(state="normal")
            self._refresh_deno_state()
            self.update_dep_status()
            if error:
                self.log(f"[오류] Deno 설치 실패: {error}")
                self.status_var.set("Deno 설치 실패")
                messagebox.showerror(
                    "오류",
                    f"{error}\n\n직접 설치 안내:\nhttps://docs.deno.com/runtime/getting_started/installation/"
                )
            else:
                version = ".".join(map(str, self.deno_version or ()))
                self.log(f"=== Deno {version} 준비 완료 ===")
                self.status_var.set(f"Deno {version} 준비 완료")
                messagebox.showinfo("완료", f"Deno {version} 설치/업데이트 완료\n\n위치:\n{target}")

        def run():
            error, staging = "", None
            try:
                os.makedirs(target, exist_ok=True)
                # 임시 폴더에 받아 실행을 확인한 뒤 교체 (실패해도 기존 Deno 유지)
                staging = tempfile.mkdtemp(prefix="staging-", dir=target)
                cmd = [
                    self._python_for_pip(), "-m", "pip", "install", "--upgrade", "--no-cache-dir",
                    "--only-binary=:all:", "--target", staging, "deno",
                ]
                self.log("명령: " + join_command(cmd))
                result = subprocess.run(
                    cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=600,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self.log(((result.stdout or "") + (result.stderr or ""))[-1500:])
                if result.returncode != 0:
                    raise RuntimeError("pip 설치에 실패했습니다. 로그를 확인하세요.")
                name = deno_exe_name()
                candidates = [os.path.join(staging, sub, name) for sub in ("bin", "Scripts")]
                found = next((p for p in candidates if os.path.isfile(p)), None)
                if not found:
                    raise RuntimeError("받은 패키지에서 Deno 실행 파일을 찾지 못했습니다.")
                os.chmod(found, 0o755)
                if not read_deno_version(found):
                    raise RuntimeError("받은 Deno 를 실행할 수 없습니다.")
                os.replace(found, os.path.join(target, name))
            except PermissionError as e:
                error = f"파일이 사용 중이거나 쓰기 권한이 없습니다. 앱을 다시 실행한 뒤 시도하세요.\n{e}"
            except subprocess.TimeoutExpired:
                error = "설치 시간이 초과되었습니다 (10분)."
            except Exception as e:
                error = str(e)
            finally:
                if staging:
                    shutil.rmtree(staging, ignore_errors=True)
            self.root.after(0, lambda: finish(error))

        threading.Thread(target=run, daemon=True).start()

    def install_or_update_gallerydl(self):
        def on_ok():
            try:
                _bootstrap_runtime()
            except Exception:
                pass
            self.gallerydl_ok = check_gallery_dl()
            if not self.gallerydl_ok:
                self.log("[안내] gallery-dl 명령이 PATH에 없습니다. 앱을 한 번 재시작하거나 Scripts 폴더를 PATH에 추가하세요.")
            self.update_dep_status()
        self._run_pip_install("gallery-dl", "gallery-dl", on_success=on_ok)

    def install_or_update_pillow(self):
        def on_ok():
            self.pil_ok = try_import_pillow()
            self.update_dep_status()
            self.root.after(0, self.refresh_queue_tree)
            self.root.after(0, self.refresh_history_tree)
        self._run_pip_install("Pillow", "Pillow", on_success=on_ok)


    def start_gallery_download(self):

        """gallery-dl을 사용해 이미지/갤러리 다운로드"""
        if not self.gallerydl_ok:
            messagebox.showwarning(
                "경고",
                "gallery-dl이 설치되어 있지 않습니다.\n상단의 [gallery-dl 설치/업데이트] 버튼을 눌러 설치해주세요."
            )
            return
        if self.is_downloading:
            messagebox.showinfo("알림", "이미 다운로드가 진행 중입니다.")
            return

        url = self.url_entry.get().strip()
        if not url:
            messagebox.showwarning("경고", "URL을 입력해주세요.")
            return
        if url.startswith("-"):
            # 명령줄 옵션으로 해석되는 입력 차단
            messagebox.showwarning("경고", "URL 형식이 올바르지 않습니다.")
            return
        outdir = self.output_path

        self.cancel_flag.clear()
        self.set_downloading_state(True)
        self.status_var.set("gallery-dl 다운로드 중...")
        self.log(f"\n=== gallery-dl 다운로드 시작 ===\nURL: {url}")

        def run():
            try:
                ensure_local_packages_path()
                py = self._python_for_pip()
                pkg = get_local_packages_dir()
                # 로컬 packages 우선: python -m gallery_dl
                cmd = [
                    py, "-m", "gallery_dl",
                    "-d", outdir,
                    "--write-metadata",
                    url,
                ]
                # 고급 옵션 실행 명령이 있으면 자리표시자 치환 후 사용
                try:
                    stored = list(self.run_cmds.get("gallerydl") or [])
                    if stored:
                        expanded = []
                        for p in stored:
                            s = str(p)
                            s = s.replace("{python}", py).replace("{outdir}", outdir)
                            s = s.replace("{url}", url).replace("{packages}", pkg)
                            expanded.append(s)
                        if expanded:
                            cmd = expanded
                except Exception:
                    pass
                env = os.environ.copy()
                prev = env.get("PYTHONPATH", "")
                env["PYTHONPATH"] = pkg + (os.pathsep + prev if prev else "")
                self.log("명령: " + " ".join(cmd))
                process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self._gallery_proc = process
                if self.cancel_flag.is_set():  # 시작 직전에 누른 취소
                    process.terminate()

                for line in process.stdout:
                    if self.cancel_flag.is_set():
                        process.terminate()
                        try:
                            process.wait(timeout=8)
                        except Exception:
                            process.kill()
                        break
                    line = line.strip()
                    if line:
                        self.log(line)

                process.wait()
                if self.cancel_flag.is_set():
                    self.log(">>> gallery-dl 다운로드가 취소되었습니다.")
                    self.root.after(0, lambda: self.status_var.set("취소됨"))
                else:
                    if process.returncode == 0:
                        self.log("=== gallery-dl 다운로드 성공 ===")
                        self.root.after(0, lambda: self.status_var.set("완료"))
                        self.add_to_history(url, "gallery-dl 다운로드", folder=outdir)
                        self.root.after(0, lambda: messagebox.showinfo("완료", "gallery-dl 다운로드가 완료되었습니다!"))
                    else:
                        self.log(f"=== gallery-dl 종료 코드: {process.returncode} ===")
                        self.root.after(0, lambda: self.status_var.set("오류 또는 일부 실패"))
                        self.root.after(0, lambda: messagebox.showwarning(
                            "안내", "다운로드 중 문제가 발생했을 수 있습니다. 로그를 확인해주세요."
                        ))
            except Exception as e:
                self.log(f"[오류] {str(e)}")
                self.root.after(0, lambda: self.status_var.set("오류 발생"))
                self.root.after(0, lambda m=str(e): messagebox.showerror("오류", m))
            finally:
                self._gallery_proc = None
                self.cancel_flag.clear()
                self.root.after(0, lambda: self.set_downloading_state(False))

        threading.Thread(target=run, daemon=True).start()

    def install_ffmpeg_helper(self):
        system = platform.system()
        self.log(f"\n=== ffmpeg 설치 도우미 (현재 OS: {system}) ===")

        if system == "Windows":
            winget = shutil.which("winget")
            if winget:
                if messagebox.askyesno("ffmpeg 설치", "Windows에서 winget으로 ffmpeg를 설치할까요?\n(관리자 권한이 필요할 수 있습니다)"):
                    self._run_ffmpeg_winget()
                return
            messagebox.showinfo(
                "ffmpeg 설치 안내 (Windows)",
                "winget이 없어 자동 설치를 할 수 없습니다.\n\n"
                "1. 확인을 누르면 다운로드 페이지가 열립니다.\n"
                "2. Windows builds 에서 essentials 버전을 받으세요.\n"
                "3. 압축 해제 후 bin 폴더를 PATH에 추가하세요.\n\n"
                "설치 후 [상태 다시 확인]을 눌러주세요."
            )
            webbrowser.open("https://ffmpeg.org/download.html#build-windows")

        elif system == "Darwin":
            if shutil.which("brew"):
                if messagebox.askyesno("ffmpeg 설치", "Homebrew로 ffmpeg를 설치할까요?"):
                    self._run_cmd_install([["brew", "install", "ffmpeg"]], "Homebrew")
                return
            messagebox.showinfo("ffmpeg 설치 안내 (macOS)", "Homebrew가 없습니다.\n터미널에서 실행하세요:\n\nbrew install ffmpeg")

        else:
            # GUI 에서는 sudo 암호를 입력할 수 없으므로 pkexec(암호 창) 우선
            priv = ["pkexec"] if shutil.which("pkexec") else ["sudo", "-n"]
            managers = [
                ("apt", [priv + ["apt", "update"], priv + ["apt", "install", "-y", "ffmpeg"]]),
                ("dnf", [priv + ["dnf", "install", "-y", "ffmpeg"]]),
                ("pacman", [priv + ["pacman", "-S", "--noconfirm", "ffmpeg"]]),
            ]
            for name, cmds in managers:
                if shutil.which(name):
                    if messagebox.askyesno("ffmpeg 설치", f"{name}로 ffmpeg를 설치할까요? (관리자 권한 필요)"):
                        self._run_cmd_install(cmds, name)
                    return
            messagebox.showinfo(
                "ffmpeg 설치 안내 (Linux)",
                "지원하는 패키지 매니저를 찾지 못했습니다.\n\n"
                "Ubuntu/Debian: sudo apt install ffmpeg\n"
                "Fedora:        sudo dnf install ffmpeg\n"
                "Arch:          sudo pacman -S ffmpeg"
            )

    def _run_ffmpeg_winget(self):
        self.log("winget으로 ffmpeg 설치를 시작합니다...")
        cmd = list(self.install_cmds.get("ffmpeg_win") or DEFAULT_INSTALL_CMDS["ffmpeg_win"])
        self._run_cmd_install([cmd], "winget")

    def _run_cmd_install(self, cmds: list, name: str):
        """명령들을 순서대로 실행. 화면 갱신은 메인 스레드에서."""
        self.status_var.set(f"{name} 실행 중...")

        def finish(returncode, error):
            self.ffmpeg_ok = self.check_ffmpeg()
            self.update_dep_status()
            if error:
                self.status_var.set("설치 실패")
                messagebox.showerror("오류", error)
            elif self.ffmpeg_ok:
                self.status_var.set("ffmpeg 준비 완료")
                messagebox.showinfo("완료", "ffmpeg가 정상적으로 인식됩니다!")
            elif returncode == 0:
                self.status_var.set("설치 후 확인 필요")
                messagebox.showinfo("안내", "설치되었습니다. 앱을 재시작한 뒤 [상태 다시 확인]을 눌러주세요.")
            else:
                self.status_var.set("ffmpeg 설치 실패")
                messagebox.showwarning("안내", "설치에 실패했습니다. 로그를 확인하거나 터미널에서 직접 설치하세요.")

        def run():
            returncode, error = 0, ""
            try:
                for cmd in cmds:
                    self.log("명령: " + join_command(cmd))
                    result = subprocess.run(
                        cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=1800,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    returncode = result.returncode
                    self.log(((result.stdout or "") + (result.stderr or ""))[-1000:])
            except Exception as e:
                error = str(e)
                self.log(f"[오류] {error}")
            self.root.after(0, lambda: finish(returncode, error))

        threading.Thread(target=run, daemon=True).start()


def _bootstrap_runtime():
    """더블클릭(.py) / exe 실행 시 공통 초기화.
    - 작업 폴더 = 앱(exe/py) 폴더
    - 의존성 경로 = (앱 폴더)/packages 를 sys.path 최우선
    """
    try:
        base = get_app_dir()
        if base and os.path.isdir(base):
            try:
                os.chdir(base)
            except Exception:
                pass
    except Exception:
        pass

    try:
        ensure_deno_path()
    except Exception:
        pass

    # 로컬 packages (pip --target 설치 위치)
    try:
        pkg = ensure_local_packages_path()
        prev = os.environ.get("PYTHONPATH", "")
        if pkg and pkg not in prev.split(os.pathsep):
            os.environ["PYTHONPATH"] = pkg + (os.pathsep + prev if prev else "")
    except Exception:
        pass


def _pip_python_executable():
    """pip 호출용 실행 파일. 더블클릭 시 pythonw.exe 이면 형제 python.exe 우선."""
    exe = sys.executable or ""
    frozen = bool(globals().get("__compiled__") or getattr(sys, "frozen", False))
    if frozen:
        return exe
    if not exe:
        return exe
    base = os.path.basename(exe).lower()
    # GUI 더블클릭은 종종 pythonw.exe
    if base == "pythonw.exe":
        candidate = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.isfile(candidate):
            return candidate
    if base == "pythonw":
        candidate = os.path.join(os.path.dirname(exe), "python")
        if os.path.isfile(candidate):
            return candidate
    return exe


if __name__ == "__main__":
    _bootstrap_runtime()
    root = tk.Tk()
    app = VideoDownloaderApp(root)

    def _on_close():
        try:
            if app._gallery_proc is not None and app._gallery_proc.poll() is None:
                app._gallery_proc.terminate()
        except Exception:
            pass
        try:
            app._save_queue()
        except Exception:
            pass
        try:
            app._save_settings()
        except Exception:
            pass
        try:
            app.save_history()
        except Exception:
            pass
        try:
            root.destroy()
        except Exception:
            pass

    try:
        root.protocol("WM_DELETE_WINDOW", _on_close)
    except Exception:
        pass
    root.mainloop()