"""Instant commands: a small English grammar matched before any model call.

    open <app or folder>       -> open "<name>"
    scroll up|down [N]         -> scroll X Y 0 DY   (N notches of 3 lines, default 3)
    scroll down a [full] page | page down | scroll up 2 pages | half a page
                               -> scroll X Y 0 DY   (a page is 85% of the frame height)
    next tab | previous tab    -> press control+tab | press control+shift+tab
    zoom in | zoom out         -> press cmd+= | press cmd+-   (ctrl on Windows and Linux)
    find | open the find bar | go back | go forward | reload | new tab | undo
    (and Spanish: buscar en esta página, atrás, adelante, recargar, nueva pestaña, deshacer)
                               -> press cmd+f | cmd+[ | cmd+] | cmd+r | cmd+t | cmd+z
                                  (ctrl+f, alt+left, alt+right, ctrl+r, ctrl+t, ctrl+z off macOS)
                                  all but undo only in a known browser (is_browser)
    press <key chord>          -> press <chord>
    click | double click | right click   -> at the pointer
    type <text>                -> type "<text>"
    again | a little more      -> within 15 s of a scroll: the same scroll
                                  (a little more: half of it)
    another page | one more page -> the same scroll again within 15 s, else one page down

Chinese (Simplified and Traditional, optional spaces, matching only; typed text
keeps exactly what was said):

    向下滚动 [3下|半页|2页|一点|很多] | 向上滚动  -> scroll X Y 0 DY (or pages)
    下一页 | 上一页 | 翻一页 | 再翻一页          -> one page down/up (repeat within 15 s)
    再滚 | 继续滚 | 再来一次 | 再多滚一点         -> the same scroll (a little more: half)
    下一个标签页 | 上一个标签页                  -> control+tab | control+shift+tab
    放大页面 | 缩小页面                         -> cmd+= | cmd=- (ctrl off macOS)
    查找 | 返回 | 前进 | 刷新 | 新建标签页 | 撤销 (browser-only, same as English)
    按 <key> | 按 command+t                     -> press <chord>
    点击这里 | 双击 | 右键                      -> at the pointer
    输入 <text>                                 -> types the text as said (Traditional kept)
    打开 <app or folder> | 打开 example.com      -> open "<name>" / "https://..."
    (Traditional forms match too: 開啟、滾動、點擊、輸入、標籤頁、刷新...)

A match becomes ordinary command lines. The session runs them through the
safety gate and its mode (dry-run, background, drive) exactly like lines a
model wrote. Anything else, including a phrase that only looks like one of
these ("open the settings and turn on dark mode", "type a reply to Anna"),
returns None and goes to the model as before. No model, network or key is
needed for a match.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass

from .act.keys import parse_combo
from .platforms import resolve_platform
from .commands import MAX_TYPE_CHARS, quote
from .commands import MAX_OPEN_CHARS as MAX_LINK_CHARS
from .open_links import instant_link, link_error

REPEAT_WINDOW_S = 15.0
NOTCH_PX = 120  # one scroll notch: 3 lines of 40 px in screenshot space
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 30
MAX_OPEN_CHARS = 60
PAGE_FRACTION = 0.85  # a page: this much of the frame height, so a little context stays
MAX_PAGES = 10

# Words that make a phrase a task for the model rather than an instant command.
_TASKY = re.compile(
    r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?]", re.I
)
_ARTICLE = re.compile(r"^(a|an|the|my|some|this|that|new)\b", re.I)
_OPEN_NAME = re.compile(r"^[\w .'&+~/-]+$")
_POLITE = re.compile(r"^(?:please\s+|hey\s+freefall[,\s]+|freefall[,\s]+|can you\s+|could you\s+)+", re.I)
# For trailing words (also app, folder and key below), match only the last
# separator and strip the rest. On a miss, \s+ retries at every space in a run.
_PLEASE_SUFFIX = re.compile(r"\splease[.!]*$", re.I)
_SCROLL = re.compile(
    r"^scroll\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:times|notches|steps|lines))?|\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more))?$",
    re.I,
)
_NUM = {"a": 1, "one": 1, "1": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_PAGE_SCROLL = re.compile(
    r"^(?:scroll|go|move)\s+(up|down)\s+(?:by\s+)?"
    r"(?:(half)\s+(?:a\s+|of\s+a\s+)?|(a|one|two|three|four|five|\d{1,2})\s+(?:full\s+|whole\s+|entire\s+)?)"
    r"(?:page|screen)s?$",
    re.I,
)
_PAGE_KEY = re.compile(r"^page\s+(up|down)$", re.I)
_ANOTHER_PAGE = re.compile(r"^(?:another|one\s+more|next)\s+(?:full\s+)?(?:page|screen)$|^another(?:\s+one)?$", re.I)
_TAB = re.compile(r"^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(next|previous|prev)\s+tab$", re.I)
_ZOOM = re.compile(r"^zoom\s+(in|out)$", re.I)
_CLICK = re.compile(r"^(?:(double|right)[\s-]+)?click(?:\s+(?:here|there|it|that))?$", re.I)
# Common app shortcuts, English and Spanish, by exact phrasing only: anything
# longer ("find Jev on this page", "go back to the inbox") goes to the model.
# Each is one key chord, so nothing is typed and no text field is involved.
_SHORTCUT_PHRASES = {
    "find": (
        r"find|find\s+(?:on|in)\s+(?:this\s+|the\s+)?page|(?:open|show)\s+(?:the\s+)?find(?:\s+bar)?"
        r"|search\s+(?:on\s+)?(?:this|the)\s+page"
        r"|abr[ea]\s+(?:la\s+)?barra\s+de\s+b[uú]squeda|buscar\s+en\s+(?:la|esta)\s+p[aá]gina"
    ),
    "back": r"(?:go\s+)?back|go\s+back\s+a\s+page|(?:ir\s+)?atr[aá]s|vuelve\s+atr[aá]s|volver(?:\s+atr[aá]s)?|regresar",
    "forward": r"go\s+forward|(?:ir\s+)?adelante|avanzar",  # a bare "forward" could mean an email
    "reload": (
        r"(?:reload|refresh)(?:\s+(?:the|this)\s+page)?"
        r"|(?:recarga|recargar|actualiza|actualizar)(?:\s+(?:la|esta)\s+p[aá]gina)?"
    ),
    "new_tab": r"(?:open\s+)?(?:a\s+)?new\s+tab|(?:abr[ea]\s+)?(?:una\s+)?nueva\s+pesta[nñ]a",
    "undo": r"undo(?:\s+(?:that|it|this))?|deshac(?:er|e)(?:\s+eso)?",
}
_SHORTCUT = re.compile("^(?:" + "|".join(f"(?P<{name}>{rx})" for name, rx in _SHORTCUT_PHRASES.items()) + ")$", re.I)
# These keys mean something else outside a browser: cmd+r is Run in Xcode and
# Reply in Mail, cmd+[ outdents in code editors, cmd+t opens the Fonts panel
# in Mail, cmd+f finds in the source, not on a page. They run locally only
# when the app input goes to is a known browser; anywhere else (or when the
# brain does not know the app) the phrase goes to the model. Undo is global.
BROWSER_ONLY = frozenset({"find", "back", "forward", "reload", "new_tab"})
# Browser app names as the clients report them (macOS localizedName, the
# Windows and Linux target's name), lowercased, without ".exe".
_BROWSER_NAMES = frozenset(
    {
        "chrome",
        "msedge",
        "edge",
        "arc",
        "orion",
        "zen",
        "zen browser",
        "duckduckgo",
        "librewolf",
        "tor browser",
        "mullvad browser",
        "waterfox",
        "floorp",
        "vivaldi",
        "sigmaos",
        "dia",
        "comet",
        "thorium",
        "yandex",
        "whale",
        "naver whale",
        "epiphany",
        "gnome web",
        "konqueror",
    }
)
# Families with channels and editions: "Google Chrome Canary", "Firefox
# Developer Edition", "Safari Technology Preview", "Microsoft Edge Beta".
_BROWSER_FAMILY = re.compile(
    r"^(?:google\s+chrome|chromium|microsoft\s+edge|mozilla\s+firefox|firefox|safari|brave(?:\s+browser)?|opera)"
    r"(?:\s.*)?$"
)


def is_browser(app: str | None) -> bool:
    """True when `app` (a reported or target app name) is a known web browser."""
    if not isinstance(app, str):
        return False
    name = re.sub(r"\.exe$", "", app.strip().lower()).strip()
    return name in _BROWSER_NAMES or bool(_BROWSER_FAMILY.match(name))


def _shortcut_keys(name: str, platform: str | None) -> tuple[str, ...]:
    mac = resolve_platform(platform) == "macos"
    if name == "back":
        return ("cmd", "[") if mac else ("alt", "left")
    if name == "forward":
        return ("cmd", "]") if mac else ("alt", "right")
    key = {"find": "f", "reload": "r", "new_tab": "t", "undo": "z"}[name]
    return ("cmd" if mac else "control", key)


_REPEAT = re.compile(
    r"^(?:(again|once\s+more|one\s+more\s+time|keep\s+going|keep\s+scrolling|scroll\s+more|more)"
    r"|((?:a\s+)?(?:little|tiny|bit|wee)(?:\s+bit)?\s+more))$",
    re.I,
)



# ------------------------------------------------------------------ Chinese
# Whisper often returns Traditional Chinese. Fold it to Simplified for
# matching only; str.translate is one character for one character, so slices
# of the original text stay aligned and typed text is always taken from the
# original string, never from the folded copy.
_TRAD_TO_SIMP = str.maketrans({
    "請": "请", "幫": "帮", "煩": "烦", "謝": "谢", "給": "给", "們": "们",
    "還": "还", "這": "这", "麼": "么", "樣": "样", "裡": "里", "裏": "里",
    "與": "与", "並": "并", "個": "个", "兩": "两", "幾": "几", "問": "问",
    "題": "题", "嗎": "吗", "說": "说", "為": "为", "話": "话", "時": "时",
    "讓": "让", "從": "从", "將": "将", "對": "对", "於": "于", "號": "号",
    "碼": "码", "處": "处", "軟": "软", "體": "体", "隨": "随", "該": "该",
    "開": "开", "啓": "启", "啟": "启", "應": "应", "動": "动", "滾": "滚",
    "轉": "转", "換": "换", "關": "关", "閉": "闭", "擴": "扩", "縮": "缩",
    "點": "点", "擊": "击", "單": "单", "雙": "双", "鍵": "键", "標": "标",
    "籤": "签", "簽": "签", "鈕": "钮", "欄": "栏", "頁": "页", "螢": "萤",
    "畫": "画", "兒": "儿", "檔": "档", "圖": "图", "資": "资", "夾": "夹",
    "錄": "录", "載": "载", "選": "选", "項": "项", "車": "车", "製": "制",
    "刪": "删", "離": "离", "複": "复", "繼": "继", "續": "续", "網": "网",
    "覽": "览", "瀏": "浏", "尋": "寻", "進": "进", "後": "后", "銷": "销",
    "樂": "乐", "視": "视", "頻": "频", "遊": "游", "戲": "戏", "終": "终",
    "機": "机", "簡": "简", "戶": "户", "連": "连", "結": "结", "捲": "卷",
    "當": "当", "內": "内", "輸": "输", "盤": "盘", "監": "监", "預": "预",
    "編": "编", "輯": "辑", "計": "计", "訊": "讯", "聞": "闻", "準": "准",
    "備": "备", "歷": "历", "曆": "历", "書": "书", "記": "记", "郵": "邮",
    "唄": "呗", "係": "系", "誌": "志", "劃": "划", "鐵": "铁", "萬": "万",
    "億": "亿", "唸": "念", "傳": "传", "說": "说", "檔": "档",
    # App, folder and settings names (系統設定, 訪達, 天氣, 音樂 ...).
    "訪": "访", "達": "达", "設": "设", "統": "统", "鐘": "钟", "氣": "气",
    "電": "电", "徑": "径", "語": "语", "腳": "脚", "號": "号", "組": "组",
    "細": "细", "節": "节", "桌": "桌", "面": "面", "項": "项", "稱": "称",
})

_HAN = re.compile(r"[\u3400-\u9fff]")
# Optional opening politeness: please / hey Freefall / can you (and the “帮我” of “请帮我”).
_CN_POLITE = re.compile(r"^\s*(?:(?:请帮我|请帮忙|请你|麻烦你|麻烦|你好|嘿|喂|请|帮我)[，,\s]*)*")
# Optional trailing politeness, stripped before matching.
_CN_PLEASE_SUFFIX = re.compile(r"(?:谢谢|谢谢你|多谢|好不好|好吗|可以吗|行吗)[。.!！?？\s]*$")
# A phrase with any of these is a task for the model, not an instant command.
_ZH_TASKY = re.compile(
    r"然后|并且|接着|而且|以及|同时|之后|以后|搜索|搜寻|搜索框|输入框|按钮|页面|网页|窗口|菜单|选项|文件夹|"
    r"打开|开启|启动|关闭|点击|单击|双击|滚动|按键"
)
# Extra words that make “打开 X” a task (“打开设置并开启深色模式”, “打开文件夹里的文件”).
_ZH_OPEN_TASKY = re.compile(_ZH_TASKY.pattern + r"|并|把|被|到|在|里|目录|标签页|新标签|输入|吗|呢")
# Task punctuation inside unquoted `type` text (quoted text may contain any of it).
_ZH_TYPE_TASKY = re.compile(r"[，,。;；:：!！?？、]")
_ZH_OPEN_NAME = re.compile(r"^[\w .'&+~/\-·\u3400-\u9fff]+$")
# Spoken Chinese folder names -> the English names OpenTarget resolves (spoken
# English names still work too: “打开 Downloads”).
_ZH_FOLDER_ALIASES = {
    "桌面": "Desktop", "桌面文件夹": "Desktop",
    "下载": "Downloads", "下载文件夹": "Downloads", "下载目录": "Downloads",
    "文稿": "Documents", "文稿文件夹": "Documents", "我的文档": "Documents", "文档": "Documents",
    "图片": "Pictures", "图片文件夹": "Pictures",
    "音乐": "Music", "音乐文件夹": "Music",
    "影片": "Movies", "电影": "Movies", "影片文件夹": "Movies",
    "应用程序": "Applications", "应用程序文件夹": "Applications", "应用文件夹": "Applications",
    "公共": "Public", "公共文件夹": "Public",
    "个人主目录": "home", "主目录": "home", "个人文件夹": "home", "主文件夹": "home",
}
# Spoken Chinese app names -> the bundle names OpenTarget and ApplicationNames
# resolve on macOS. Unknown names are kept as said (localized bundle names still
# resolve through ApplicationNames.installed / the running-app lookup).
_ZH_APP_ALIASES = {
    "访达": "Finder",
    "系统设置": "System Settings", "系统偏好设置": "System Settings", "设置": "System Settings",
    "偏好设置": "System Settings", "显示与亮度": "System Settings", "显示器设置": "System Settings",
    "照片": "Photos", "备忘录": "Notes", "提醒事项": "Reminders", "日历": "Calendar",
    "邮件": "Mail", "信息": "Messages", "地图": "Maps", "计算器": "Calculator",
    "终端": "Terminal", "预览": "Preview", "文本编辑": "TextEdit", "活动监视器": "Activity Monitor",
    "磁盘工具": "Disk Utility", "系统信息": "System Information", "字体册": "Font Book",
    "控制台": "Console", "时钟": "Clock", "天气": "Weather", "股市": "Stocks",
    "图书": "Books", "播客": "Podcasts", "电视": "TV", "视频": "TV", "通讯录": "Contacts",
    "家庭": "Home", "快捷指令": "Shortcuts", "语音备忘录": "Voice Memos", "脚本编辑器": "Script Editor",
    "系统资讯": "System Information", "系统设置应用": "System Settings", "设置应用": "System Settings",
    "Safari浏览器": "Safari", "谷歌浏览器": "Google Chrome", "Chrome": "Google Chrome",
    "火狐": "Firefox", "火狐浏览器": "Firefox",
}
# Names that only make sense inside a longer request: never `open "<name>"`.
_ZH_OPEN_RESERVED = frozenset({
    "标签页", "新标签页", "新分页", "新标签", "窗口", "网页", "页面", "链接", "网址", "网站",
    "文件", "文件夹", "目录", "应用", "程序", "选项", "菜单", "按钮", "输入框", "搜索框",
    "它", "这个", "那个", "这里", "那里", "这儿", "那儿", "上面", "下面", "标签", "分页",
    "页签", "浏览器", "新窗口", "新页面",
})

_ZH_SHORTCUT = {
    phrase: name
    for name, phrases in {
        "find": ("查找", "查找页面", "页内查找", "页面内查找", "当前页面查找", "查找当前页面",
                 "网页内查找", "查找栏", "查找框", "打开查找栏", "打开查找框", "打开查找"),
        "back": ("返回", "后退", "回退", "回到上一页", "返回上一页", "后退一页", "后退一步"),
        "forward": ("前进", "前往下一页", "前进一页", "到下一页", "回到下一页"),
        "reload": ("刷新", "刷新页面", "重新加载", "重新载入", "重新整理", "重载"),
        "new_tab": ("新建标签页", "打开新标签页", "新开标签页", "新标签页", "新建标签", "新标签"),
        "undo": ("撤销", "撤消", "取消上一步", "撤销上一步"),
    }.items()
    for phrase in phrases
}

_ZH_KEY_NAMES = {
    "回车": "return", "换行": "return", "空格": "space", "空格键": "space",
    "制表符": "tab", "制表": "tab",
    "删除": "delete", "退格": "delete", "退格键": "delete", "删除键": "delete",
    "前向删除": "forwarddelete", "向前删除": "forwarddelete",
    "退出": "escape", "转义": "escape", "退出键": "escape",
    "上箭头": "up", "下箭头": "down", "左箭头": "left", "右箭头": "right",
    "上方向": "up", "下方向": "down", "左方向": "left", "右方向": "right",
    "方向键上": "up", "方向键下": "down", "方向键左": "left", "方向键右": "right",
    "上方向键": "up", "下方向键": "down", "左方向键": "left", "右方向键": "right",
    "上键": "up", "下键": "down", "左键": "left", "右键": "right",
    "向上翻页": "pageup", "向下翻页": "pagedown", "上翻页": "pageup", "下翻页": "pagedown",
    "上一页键": "pageup", "下一页键": "pagedown",
    "主页": "home", "行首": "home", "行尾": "end", "结束": "end",
    "命令": "cmd", "选项键": "option", "控制": "control", "控制键": "control",
    "上档": "shift", "换档": "shift", "换挡": "shift", "加号": "+",
}
_ZH_KEY_RE = re.compile("|".join(re.escape(k) for k in sorted(_ZH_KEY_NAMES, key=len, reverse=True)))
_ZH_KEY_SUFFIX = re.compile(r"键$")

_ZH_REPEAT_SAME = frozenset({
    "再滚", "再滚动", "再滚一次", "再滚动一次", "再滚一下", "再滚动一下", "再滚动一遍", "再滚一遍",
    "继续滚", "继续滚动", "继续往下滚", "继续往下滚动", "继续向上滚动", "继续向上滚",
    "再来一次", "重复一次", "重复", "重复刚才的滚动",
})
_ZH_REPEAT_SMALL = frozenset({
    "再滚一点", "再滚动一点", "再滚动一点", "再滚一点吧", "再多滚一点", "再多滚动一点", "多滚一点",
    "再多滚一点", "再滚动一些", "再多滚动一些", "再滚一点点", "再滚动一点点",
})
_ZH_REPEAT_MORE = frozenset({"再来一点", "再多一点", "再滚一些", "再多滚一些"})
_ZH_ANOTHER_PAGE = frozenset({"再翻一页", "再翻一屏", "再翻一屏幕", "再翻页", "再来一页", "再来一屏",
                              "再翻一页吧", "另一页", "再向下翻一页", "再向上翻一页"})

_ZH_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}


def _fold_cn(text: str) -> str:
    """Traditional -> Simplified for matching only (typed text keeps the original)."""
    return text.translate(_TRAD_TO_SIMP)


def _zh_number(s: str) -> int | None:
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if "十" in s:
        tens, _, ones = s.partition("十")
        t = 1 if not tens else _ZH_DIGITS.get(tens)
        o = 0 if not ones else _ZH_DIGITS.get(ones)
        if t is None or o is None:
            return None
        return t * 10 + o
    if len(s) == 1:
        return _ZH_DIGITS.get(s)
    return None


def _zh_unquote(s: str) -> str | None:
    s = s.strip()
    pairs = {"“": "”", "「": "」", "『": "』", "‘": "’"}
    if len(s) >= 2 and s[0] in pairs and s[-1] == pairs[s[0]]:
        return s[1:-1]
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    return None


def _zh_pages_or_notches(suffix: str, sign: int) -> Intent | None:
    """Scroll suffix after “向下滚动”: “” (default), “一下”, “3下”, “半页”, “2页”, “很多”. None: not a scroll."""
    if suffix in ("", "起来", "下去", "上来"):
        return Intent("scroll", dy=sign * DEFAULT_NOTCHES * NOTCH_PX)
    if suffix in ("一下", "下", "点", "一点", "一点儿", "一点点", "一下下", "些", "一小点"):
        return Intent("scroll", dy=sign * NOTCH_PX)
    if suffix in ("一些", "差不多"):
        return Intent("scroll", dy=sign * DEFAULT_NOTCHES * NOTCH_PX)
    if suffix in ("多", "多一点", "多一下", "很多", "很多下", "很多点", "一大段", "一大截", "一大屏"):
        return Intent("scroll", dy=sign * 8 * NOTCH_PX)
    # Pages: “页”, “半页”, “一页”, “2页”, “一页半”, “一整页”, “屏幕”, “半屏”.
    m = re.fullmatch(r"(半|[0-9]{1,2}|[一二两三四五六七八九十]{1,2}|整|一整)(?:个)?(?:页|屏|屏幕|画面)(半)?", suffix)
    if m and not (m.group(1) == "半" and m.group(2)):
        n = 0.5 if m.group(1) == "半" else _zh_number("一" if m.group(1) in ("整", "一整") else m.group(1))
        if n is None:
            return None
        pages = n + (0.5 if m.group(2) else 0.0)
        if not (0.5 <= pages <= MAX_PAGES):
            return None
        return Intent("scroll", pages=sign * pages)
    # Notches: “3下”, “两格”, “十行”, “5次”, and a bare “5”.
    m = re.fullmatch(r"([0-9]{1,2}|[一二两三四五六七八九十]{1,2}|整)(?:个)?(?:格|次|下|行|步)", suffix)
    if not m and re.fullmatch(r"[0-9]{1,2}", suffix):
        m = re.fullmatch(r"([0-9]{1,2})", suffix)
    if m:
        n = _zh_number("一" if m.group(1) == "整" else m.group(1))
        if n is None or not 1 <= n <= MAX_NOTCHES:
            return None
        return Intent("scroll", dy=sign * n * NOTCH_PX)
    return None


def _zh_page_turn(suffix: str, sign: int) -> Intent | None:
    """Scroll suffix after “翻”: “”, “页”, “一页”, “下一页”, “上一页”, “半页”, “2页”."""
    if suffix in ("", "页", "屏", "屏幕", "画面", "一页", "一屏", "一屏幕", "一画面"):
        return Intent("scroll", pages=float(sign))
    if suffix in ("下一页", "下一屏", "下一屏幕", "下一画面"):
        return Intent("scroll", pages=1.0)
    if suffix in ("上一页", "上一屏", "上一屏幕", "上一画面"):
        return Intent("scroll", pages=-1.0)
    if suffix in ("半页", "半屏", "半屏幕", "半画面"):
        return Intent("scroll", pages=0.5 * sign)
    m = re.fullmatch(r"(半|[0-9]{1,2}|[一二两三四五六七八九十]{1,2}|整|一整)(?:个)?(?:页|屏|屏幕|画面)(半)?", suffix)
    if m and not (m.group(1) == "半" and m.group(2)):
        n = 0.5 if m.group(1) == "半" else _zh_number("一" if m.group(1) in ("整", "一整") else m.group(1))
        if n is None:
            return None
        pages = n + (0.5 if m.group(2) else 0.0)
        if not (0.5 <= pages <= MAX_PAGES):
            return None
        return Intent("scroll", pages=sign * pages)
    return None


def _last_scroll_intent(
    last_scroll: tuple[float, int, int] | None, now: float | None, scale: float, fallback: str | None = None
) -> Intent | None:
    if last_scroll is not None and now is not None:
        t, dx, dy = last_scroll
        if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
            return Intent("repeat", dx=dx, dy=dy, scale=scale)
    if fallback is not None:
        return Intent("scroll", pages=1.0)
    return None


def _match_chinese(
    text: str,
    *,
    last_scroll: tuple[float, int, int] | None = None,
    now: float | None = None,
    platform: str | None = None,
    app: str | None = None,
) -> Intent | None:
    """Chinese instant commands (Simplified and Traditional); None: not one, send to the model."""
    raw = text.strip()
    folded = _fold_cn(raw)
    polite = _CN_POLITE.match(folded)
    start = polite.end() if polite else 0
    wo = raw[start:].strip()
    wf = folded[start:].strip()
    if not wf or len(wo) != len(wf):
        return None

    # type: exact characters the user said (Traditional stays Traditional; never
    # the folded copy); quoted text may contain punctuation and task words.
    m = re.match(r"^输入\s*[:：]?\s*(.*)$", wf, re.S)
    if m:
        body_orig = wo[m.start(1):].strip()
        cand = body_orig
        if not cand.endswith(tuple("”」』\"'’")):
            cand = cand.rstrip("。.!！ ").strip()
        q = _zh_unquote(cand)
        if q is not None:
            body = q
            quoted = True
        else:
            body = cand
            quoted = False
        if not body or len(body) > MAX_TYPE_CHARS or "\n" in body or not body.isprintable():
            return None
        if not quoted and (_ZH_TASKY.search(_fold_cn(body)) or _ZH_TYPE_TASKY.search(body)):
            return None
        return Intent("type", text=body)

    wf_cmd = _CN_PLEASE_SUFFIX.sub("", wf).strip().rstrip("。！？，、；：")
    c = re.sub(r"\s+", "", wf_cmd).rstrip("。.!！?？,，、;；:：")
    c = re.sub(r"(?:吧|啊|呀|哦|嘛)+$", "", c)
    if not c:
        return None

    # Shortcuts first: “打开新标签页” is cmd+t in a browser, never open(filename).
    if c in _ZH_SHORTCUT:
        name = _ZH_SHORTCUT[c]
        if name in BROWSER_ONLY and not is_browser(app):
            return None
        return Intent("press", keys=_shortcut_keys(name, platform))

    m = re.fullmatch(r"(?:切换到|切到|跳到|转到|换到|去)?(上|下)一?个?(?:标签页|标签|分页|页签)", c)
    if m:
        keys = ("control", "tab") if m.group(1) == "下" else ("control", "shift", "tab")
        return Intent("press", keys=keys)

    m = re.fullmatch(r"(?:页面|网页|视图|画面|界面)?(放大|缩小)(?:页面|网页|视图|画面|界面)?(?:一点|一下|一点儿)?", c)
    if m:
        shortcut = "cmd" if resolve_platform(platform) == "macos" else "control"
        return Intent("press", keys=(shortcut, "=") if m.group(1) == "放大" else (shortcut, "-"))

    # Click at the pointer (strict: “点击搜索按钮” goes to the model).
    if re.fullmatch(r"(?:点击|单击|点一下)(?:这里|那里|这儿|那儿|它|这个|那个)?", c):
        return Intent("click")
    if re.fullmatch(r"双击(?:这里|那里|这儿|那儿|它|这个|那个)?", c):
        return Intent("click", count=2)
    if re.fullmatch(
        r"(?:(?:按|点击|单击|点一下)(?:鼠标)?)?(?:右键|右击)(?:点击|单击|点一下|一下)?(?:这里|那里|这儿|那儿|它|这个|那个)?",
        c,
    ):
        return Intent("click", button="right")

    # Press a key chord: “按回车”, “按下 command+k”, “按 control shift t”.
    m = re.match(r"^按(?:下)?\s*(.+)$", wf_cmd)
    if m:
        chord = m.group(1).strip().rstrip("。.!！")
        chord = _ZH_KEY_SUFFIX.sub("", chord) if chord.endswith("键") and chord not in _ZH_KEY_NAMES else chord
        if chord in _ZH_KEY_NAMES:
            chord = _ZH_KEY_NAMES[chord]
        chord = _ZH_KEY_RE.sub(lambda mm: _ZH_KEY_NAMES[mm.group(0)], chord)
        if _HAN.search(chord):
            return None
        words = chord.replace("+", " ").split()
        if not words or len(words) > 5:
            return None
        keys = parse_combo("+".join(words))
        if keys is None:
            return None
        return Intent("press", keys=tuple(keys))

    # Open an app, folder or link. Shortcuts were handled above. wf_cmd is a
    # prefix of wf (Traditional->Simplified is one character per character), so
    # slices at the same positions in wo keep the user's original characters.
    m = re.fullmatch(r"(?:打开|开启|启动|运行)\s*(.+?)", wf_cmd)
    if m:
        body_start = m.start(1)
        gu = wo[body_start:len(wf_cmd)].strip()
        # Drop a trailing category word: “打开设置应用”, “打开访达 app”,
        # “打开“下载”文件夹”. Known folder names such as “应用程序” are kept
        # whole (they are also folder aliases below).
        q = _zh_unquote(gu)
        if q is not None:
            gu = q.strip()
        elif _fold_cn(gu) not in _ZH_FOLDER_ALIASES and _fold_cn(gu) not in _ZH_APP_ALIASES:
            cat = re.search(
                r"(?:\s*(?:应用程序|应用程式|应用|文件夹|资料夹|目录|app|application|folder))$", gu, re.I
            )
            if cat:
                gu = gu[: cat.start()].strip()
                q = _zh_unquote(gu)
                if q is not None:
                    gu = q.strip()
        target_u = gu
        target_f = _fold_cn(target_u)
        # Spoken folder/app names -> canonical names the macOS client resolves.
        for aliases in (_ZH_FOLDER_ALIASES, _ZH_APP_ALIASES):
            if target_f in aliases:
                target_u = aliases[target_f]
                target_f = target_u
                break
        # A bare web address becomes a link (keep the original characters).
        link = instant_link(target_u) if target_u else None
        if link:
            return Intent("open", text=link)
        if (
            not target_u
            or len(target_u) > MAX_OPEN_CHARS
            or len(target_u.split()) > 4
            or not _ZH_OPEN_NAME.match(target_u)
            or _ZH_TYPE_TASKY.search(target_u)
            or _ZH_OPEN_TASKY.search(target_f)
            or target_f in _ZH_OPEN_RESERVED
            or target_u in _ZH_OPEN_RESERVED
        ):
            return None
        return Intent("open", text=target_u)

    # Scroll. Direction form: (向|往|朝)?(上|下)滚(动)?; imperative: 滚(动)?(上|下)(去|来)?; 滚起来.
    m = re.match(r"^(?:[向往朝]|往)(上|下)滚(?:动)?(.*)$", c) or re.match(r"^(上|下)滚(?:动)?(.*)$", c)
    if m is None:
        m = re.match(r"^滚(?:动)?(上|下)(?:去|来)?(.*)$", c)
    if m is None and c in ("滚起来", "滚动起来", "往下滚起来", "滚", "滚动"):
        return Intent("scroll", dy=DEFAULT_NOTCHES * NOTCH_PX)
    if m is None and c == "翻页":
        return Intent("scroll", pages=1.0)
    if m:
        sign = 1 if m.group(1) == "下" else -1
        out = _zh_pages_or_notches(m.group(2), sign)
        return out
    # Directionless forms: “滚半页”, “滚动2页”, “滚一下”, “滚动3下”.
    m = re.match(r"^滚(?:动)?(.+)$", c)
    if m:
        return _zh_pages_or_notches(m.group(1), 1)

    # Turn pages: 下一页 / 上一页 / 翻一页 / 翻到下一页 / 往下翻一页 / 向下翻页.
    if c in ("下一页", "下一屏", "下一屏幕", "下一画面", "下一页屏幕"):
        return Intent("scroll", pages=1.0)
    if c in ("上一页", "上一屏", "上一屏幕", "上一画面"):
        return Intent("scroll", pages=-1.0)
    m = re.fullmatch(r"(?:(?:[向往朝]|往)(上|下))?(?:翻|翻动)(?:到)?(.*)", c)
    if m:
        suffix = m.group(2)
        if m.group(1):
            sign = 1 if m.group(1) == "下" else -1
            out = _zh_page_turn(suffix, sign)
        else:
            # No direction word: “翻页”(down), “下一页/上一页” carry their own direction.
            if suffix in ("下一页", "下一屏", "下一屏幕", "下一画面"):
                out = Intent("scroll", pages=1.0)
            elif suffix in ("上一页", "上一屏", "上一屏幕", "上一画面"):
                out = Intent("scroll", pages=-1.0)
            else:
                out = _zh_page_turn(suffix, 1)
        if out is not None:
            return out
    # “翻到第N页”/“翻到顶部/底部” are not one of the instant forms: let the model handle them.

    # Repeat: “再滚”, “再来一次”, “继续滚动”, “再多滚一点”, “再翻一页”.
    if c in _ZH_REPEAT_SAME:
        out = _last_scroll_intent(last_scroll, now, 1.0)
        if out is not None:
            return out
        return None
    if c in _ZH_REPEAT_SMALL:
        out = _last_scroll_intent(last_scroll, now, 0.5)
        if out is not None:
            return out
        return None
    if c in _ZH_REPEAT_MORE:
        out = _last_scroll_intent(last_scroll, now, 1.0)
        if out is not None:
            return out
        if "滚" in c:
            return Intent("scroll", dy=DEFAULT_NOTCHES * NOTCH_PX)
        return None
    if c in _ZH_ANOTHER_PAGE:
        out = _last_scroll_intent(last_scroll, now, 1.0, fallback="page")
        if out is not None and out.kind == "scroll" and "再" not in c:
            return Intent("scroll", pages=1.0)
        if out is not None and out.kind == "scroll":
            return Intent("scroll", pages=1.0)
        return out
    if c in ("再来一下", "再一下", "重复一下", "重来一次"):
        return _last_scroll_intent(last_scroll, now, 1.0)
    return None

class InstantError(ValueError):
    """A matched command that cannot run here; the message is for the user."""


@dataclass(frozen=True)
class Intent:
    kind: str  # open | scroll | press | click | type | repeat
    text: str = ""  # open: the name; type: the text
    keys: tuple[str, ...] = ()
    dx: int = 0
    dy: int = 0
    button: str = "left"
    count: int = 1
    scale: float = 1.0  # repeat: 1 = again, 0.5 = a little more
    pages: float = 0.0  # scroll: signed pages (down > 0); plan() turns it into pixels of the frame


def _quoted(s: str) -> str | None:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'“":
        return s[1:-1]
    if len(s) >= 2 and s[0] == "“" and s[-1] == "”":
        return s[1:-1]
    return None


def match(
    text: str,
    *,
    last_scroll: tuple[float, int, int] | None = None,
    now: float | None = None,
    platform: str | None = None,
    app: str | None = None,
) -> Intent | None:
    """The instant command `text` asks for, or None (send it to the model).

    `last_scroll` is (time, dx, dy) of the last scroll that ran in this
    session; "again" and "a little more" match only within 15 s of it.
    `platform` (session.create; None: the brain's own OS): zoom uses ctrl off macOS.
    `app` is the app input goes to (the target app, else the frontmost app
    the client reports; None: unknown). Find, back, forward, reload and new
    tab match only when it is a known browser (BROWSER_ONLY).
    """
    if not isinstance(text, str) or "\n" in text.strip() or len(text) > MAX_TYPE_CHARS + 16:
        return None
    if _HAN.search(text):
        intent = _match_chinese(text, last_scroll=last_scroll, now=now, platform=platform, app=app)
        if intent is not None:
            return intent
        # Not a Chinese instant command: mixed forms like “type 你好” still
        # fall through to the English verb grammar before going to the model.
    # Do this before stripping sentence punctuation: a final dot or ! may
    # belong to the address. Keep multi-part requests on the planner path.
    request = _POLITE.sub("", text.strip())
    if please := _PLEASE_SUFFIX.search(request):
        request = request[: please.start()].rstrip().removesuffix(",")
    if match_open := re.fullmatch(r"open\s+(.+)", request, re.I):
        rest = match_open[1]
        quoted = _quoted(rest)
        if quoted is not None or not any(c.isspace() for c in rest):
            link = instant_link(quoted or rest)
            # A dictated sentence ends in a full stop: "Open Amazon.com."
            # Retry an unquoted bare name without one trailing period, and
            # keep the result only when it is an https link to a host with a
            # real TLD. Quoted addresses and anything with a path, query or
            # fragment keep the period, which may belong to the address.
            # App names win: "Notes." and "Safari.app." are no host, so they
            # stay app names below. The retry runs before accepting a
            # scheme-like reading ("example.org:8443." reads as a scheme).
            if (
                quoted is None
                and rest.endswith(".")
                and not any(c in rest for c in "/#?")
                and (link is None or not link.startswith("https://"))
            ):
                retry = instant_link(rest[:-1])
                if retry is not None and retry.startswith("https://"):
                    link = retry
            if link:
                return Intent("open", text=link)
    s = request.replace("’", "'").rstrip(" .!").strip()
    if not s:
        return None
    low = s.lower()
    # Split the verb on any whitespace run, not just a literal space: pasted
    # or dictated text may carry a tab or nonbreaking space after the verb
    # ("press\tcmd+t"), which must not send the command to the model (#422).
    verb_match = re.match(r"^(\S+)(?:\s+(.*))?$", s, re.S)
    if verb_match is None:
        return None
    verb = verb_match.group(1).lower()
    rest = (verb_match.group(2) or "").strip()

    # Quoted words are text to act on, never a shortcut ("search 'undo'").
    if not any(q in s for q in "\"'“”‘«»"):
        # Dictation and some keyboards send decomposed accents ("atra" plus a
        # combining acute), which the phrases below never match. Normalise
        # only this copy: the text that gets typed must stay as it was sent.
        m = _SHORTCUT.match(unicodedata.normalize("NFC", low).lstrip("¡¿").strip())
        if m and m.lastgroup:
            if m.lastgroup in BROWSER_ONLY and not is_browser(app):
                # Not here, and not as anything else either: "open the find
                # bar" must not become `open "find bar"`.
                return None
            return Intent("press", keys=_shortcut_keys(m.lastgroup, platform))

    if verb == "type" and rest:
        q = _quoted(rest)
        if q is not None:
            body = q
        else:
            # Unquoted: literal text only when it does not read like a task
            # ("type a reply to Anna" goes to the model; quote it to type it).
            body = rest
            if _ARTICLE.match(body) or _TASKY.search(body):
                return None
        if not body or len(body) > MAX_TYPE_CHARS or "\n" in body or not body.isprintable():
            return None
        return Intent("type", text=body)

    if verb == "open" and rest:
        name = re.sub(r"^(the|my)\s+", "", rest, flags=re.I).strip()
        name = re.sub(r"\s(app|application)$", "", name, flags=re.I).strip()
        name = re.sub(r"\sfolder$", "", name, flags=re.I).strip()
        if (
            not name
            or len(name) > MAX_OPEN_CHARS
            or len(name.split()) > 4
            or not _OPEN_NAME.match(name)
            or _ARTICLE.match(name)
            or _TASKY.search(name)
            or name.lower() in {"tab", "window", "it", "this", "that", "up", "a new tab", "new tab"}
        ):
            return None
        return Intent("open", text=name)

    m = _SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        notches = DEFAULT_NOTCHES
        if m.group(2):
            notches = int(m.group(2))
            if not 1 <= notches <= MAX_NOTCHES:
                return None
        elif m.group(3):
            word = m.group(3)
            notches = 8 if "lot" in word else DEFAULT_NOTCHES if word == "more" else 1
        return Intent("scroll", dy=sign * notches * NOTCH_PX)

    m = _PAGE_SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        if m.group(2):
            return Intent("scroll", pages=sign * 0.5)
        n = _NUM.get(m.group(3)) or int(m.group(3))
        if not 1 <= n <= MAX_PAGES:
            return None
        return Intent("scroll", pages=float(sign * n))

    m = _PAGE_KEY.match(low)
    if m:
        return Intent("scroll", pages=1.0 if m.group(1) == "down" else -1.0)

    if _ANOTHER_PAGE.match(low):
        if last_scroll is not None and now is not None:
            t, dx, dy = last_scroll
            if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
                return Intent("repeat", dx=dx, dy=dy)
        if low.startswith("another") and "page" not in low and "screen" not in low:
            return None  # a bare "another" means nothing without a scroll just before
        return Intent("scroll", pages=1.0)

    m = _TAB.match(low)
    if m:
        keys = ("control", "tab") if m.group(1) == "next" else ("control", "shift", "tab")
        return Intent("press", keys=keys)

    m = _ZOOM.match(low)
    if m:
        shortcut = "cmd" if resolve_platform(platform) == "macos" else "control"  # ctrl on Windows and Linux
        return Intent("press", keys=(shortcut, "=") if m.group(1) == "in" else (shortcut, "-"))

    if verb == "press" and rest:
        chord = re.sub(r"^(the\s+)", "", rest, flags=re.I)
        chord = re.sub(r"\s(key|keys)$", "", chord, flags=re.I).strip()
        words = chord.replace("+", " ").split()
        if not words or len(words) > 5:
            return None
        keys = parse_combo("+".join(words))
        if keys is None:
            return None
        return Intent("press", keys=tuple(keys))

    m = _CLICK.match(low)
    if m:
        modifier = m.group(1)
        if modifier == "double":
            return Intent("click", count=2)
        if modifier == "right":
            return Intent("click", button="right")
        return Intent("click")

    m = _REPEAT.match(low)
    if m and last_scroll is not None and now is not None:
        t, dx, dy = last_scroll
        if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
            return Intent("repeat", dx=dx, dy=dy, scale=0.5 if m.group(2) else 1.0)
    return None


def _scaled(v: int, k: float) -> int:
    """`v` times `k`, at least one 40 px line, same direction."""
    if not v:
        return 0
    return int(math.copysign(max(40, round(abs(v) * k)), v))


def plan(intent: Intent, width: int, height: int, pointer: tuple[int, int] | None = None) -> list[str]:
    """Command lines for `intent` on a frame of `width` x `height` pixels.

    `pointer` is the user's pointer in that frame's pixels, or None when it
    is unknown or outside the frame. Scrolls land at the pointer when known
    (the pointer then does not jump), else at the frame centre. A click
    needs the pointer.
    """
    if width <= 0 or height <= 0:
        raise InstantError("no screen frame yet")
    if pointer is not None and not (0 <= pointer[0] < width and 0 <= pointer[1] < height):
        pointer = None
    x, y = pointer if pointer is not None else (width // 2, height // 2)
    k = intent.kind
    if k == "scroll":
        dy = intent.dy
        if intent.pages:
            dy = int(math.copysign(max(NOTCH_PX, round(abs(intent.pages) * height * PAGE_FRACTION)), intent.pages))
        return [f"scroll {x} {y} {intent.dx} {dy}"]
    if k == "repeat":
        return [f"scroll {x} {y} {_scaled(intent.dx, intent.scale)} {_scaled(intent.dy, intent.scale)}"]
    if k == "press":
        return ["press " + "+".join(intent.keys)]
    if k == "type":
        return ["type " + quote(intent.text)]
    if k == "open":
        if error := link_error(intent.text):
            raise InstantError(error)
        if len(intent.text) > MAX_LINK_CHARS:
            raise InstantError(f"open address exceeds {MAX_LINK_CHARS} characters")
        return ["open " + quote(intent.text)]
    if k == "click":
        if pointer is None:
            raise InstantError(
                "Point at what to click, then hold the talk keys and say “click”: "
                "the pointer is not over the screen Freefall sees."
            )
        if intent.count == 2:
            return [f"double {x} {y}"]
        return [f"click {x} {y}" + (" right" if intent.button == "right" else "")]
    raise InstantError(f"unknown instant command {k!r}")


def pointer_in_frame(gx: float, gy: float, frame, displays: dict) -> tuple[int, int] | None:
    """Global Quartz point -> pixels of `frame`, or None when outside it.

    A cropped frame (target-app capture) carries `region` [x, y, w, h] in
    global points; a whole-display frame maps through its display's origin
    and size from `session.create`.
    """
    if not (isinstance(gx, (int, float)) and isinstance(gy, (int, float)) and math.isfinite(gx) and math.isfinite(gy)):
        return None
    region = frame.meta.get("region")
    if isinstance(region, list) and len(region) == 4 and all(isinstance(v, (int, float)) for v in region):
        ox, oy, w_pt, h_pt = region
    else:
        d = displays.get(frame.meta.get("display"))
        if not d:
            return None
        try:
            ox, oy = float(d["origin"][0]), float(d["origin"][1])
            w_pt, h_pt = float(d["width_pt"]), float(d["height_pt"])
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    if not (w_pt > 0 and h_pt > 0):
        return None
    lx, ly = gx - ox, gy - oy
    if not (0 <= lx < w_pt and 0 <= ly < h_pt):
        return None
    return int(lx * frame.width / w_pt), int(ly * frame.height / h_pt)
