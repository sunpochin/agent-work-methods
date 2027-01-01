#!/usr/bin/env python3
"""檔案用途：用標準函式庫驗證套件完整、相對連結與供應鏈安全邊界。所在層：維護檢查。主要關聯：tests/test_bundle.py、tests/test_supply_chain_hardening.py、provenance.json。"""
import argparse
import hashlib
import html
import json
import re
import stat
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
IGNORED = {".git", "__pycache__", ".venv", "node_modules", "dist"}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def is_allowed_asset_png(relative, path):
    # 僅放行根目錄 assets/ 直接層級且副檔名為小寫 .png 的 PNG 簽章檔，避免子目錄或大小寫差異突破 assets/*.png 邊界。
    if len(relative.parts) != 2 or relative.parts[0] != "assets" or path.suffix != ".png":
        return False
    with path.open("rb") as stream:
        return stream.read(len(PNG_SIGNATURE)) == PNG_SIGNATURE

# 惡意 Skill 常見的敏感檔名與副檔名；比對時一律轉小寫以防大小寫繞過。
PROTECTED_FILENAMES = {
    ".env",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "credentials.json",
}
PROTECTED_SUFFIXES = {".pem", ".p12", ".pfx", ".key", ".p8", ".jks", ".keystore", ".kdbx"}

# 純文字 Skill 資料夾禁止夾帶可執行檔或腳本 dropper。
SKILL_EXECUTABLE_SUFFIXES = {
    ".sh",
    ".bash",
    ".zsh",
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".rb",
    ".pl",
    ".php",
    ".ps1",
    ".bat",
    ".cmd",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
}

# 涵蓋常見雲端、AI、套件庫、通訊軟體與資料庫連線字串憑證。
CREDENTIAL_RE = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{36}"
    r"|github_pat_[A-Za-z0-9]{22}_[A-Za-z0-9]{59}"
    r"|(?:AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}"
    r"|sk-ant-(?:api03|admin01)-[A-Za-z0-9_-]{20,}"
    r"|sk-(?:proj|svcacct|live|test)-[A-Za-z0-9_-]{20,}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|xox[baprs]-[0-9]{10,13}-[0-9A-Za-z-]{10,}"
    r"|https://hooks\.slack\.com/services/T[A-Z0-9]{8,}/B[A-Z0-9]{8,}/[A-Za-z0-9]{20,}"
    r"|npm_[A-Za-z0-9]{36}"
    r"|pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{50,}"
    r"|(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{24,}"
    r"|glpat-[A-Za-z0-9_-]{20,}"
    r"|hf_[A-Za-z0-9]{34,}"
    r"|-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
    r"|(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|rediss)://[^/\s:@]+:[^/\s@]+@[^\s]+"
)

# 本機路徑偵測同時涵蓋 POSIX 與 Windows 家目錄，但放行文件示範用的 example。
POSIX_HOME_RE = re.compile(r"/(?:Users|home)/(?!example(?:/|\b))[^/\s]+")
WINDOWS_HOME_RE = re.compile(r"[A-Za-z]:\\Users\\(?!example(?:\\|\b))[^\\\s]+")

# 以純 ASCII 跳脫字元表達隱形與雙向控制碼，避免檢查器本身誤觸自己設定的規則。
BIDI_CONTROL_RE = re.compile(r"[\u202a-\u202e\u2066-\u2069\u200e\u200f\u061c]")
INVISIBLE_UNICODE_RE = re.compile(
    r"[\u200b-\u200d\u2060-\u2064\ufeff\u00ad\u034f\u180e\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)
CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u0080-\u009f]")
ASCII_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

# Markdown 與 HTML 連結偷渡掃描規則；複雜配對與標籤掃描改以線性掃描器實作，避免正則回溯 ReDoS 與語法繞過。
AUTOLINK_RE = re.compile(r"<([a-zA-Z][a-zA-Z0-9+.-]*:[^<>\s]+)>")
HTML_TAG_START_RE = re.compile(r"<([a-zA-Z][a-zA-Z0-9:-]*)(?=[\s/>])")
HTML_LINK_ATTRS = {"href", "src", "srcset", "xlink:href", "data", "action", "formaction"}
DANGEROUS_HTML_TAGS = {"script", "iframe", "object", "embed", "form", "meta", "base", "svg", "style"}
HTML_LINK_TAGS = {"a", "img", "link", "area", "source", "audio", "video", "track"}


def unicode_problems(text):
    """檢查雙向排版欺騙、Unicode Tag 隱形指令與終端控制字元。"""
    problems = []
    if BIDI_CONTROL_RE.search(text):
        problems.append("bidi-control")
    if INVISIBLE_UNICODE_RE.search(text):
        problems.append("invisible-unicode")
    if CONTROL_CHAR_RE.search(text):
        problems.append("control-character")
    return problems


def public_problems(path, content):
    problems = []
    if (
        any(
            part.lower() in PROTECTED_FILENAMES or part.lower().startswith(".env.")
            for part in path.parts
        )
        or path.suffix.lower() in PROTECTED_SUFFIXES
    ):
        problems.append("protected-file")
    if CREDENTIAL_RE.search(content):
        problems.append("credential-pattern")
    if POSIX_HOME_RE.search(content) or WINDOWS_HOME_RE.search(content):
        problems.append("personal-home-path")
    # 同時檢查路徑與內容，先在讀檔前攔截 Bidi 檔名偽裝。
    for issue in unicode_problems(path.as_posix()) + unicode_problems(content):
        if issue not in problems:
            problems.append(issue)
    return problems


def _multi_unquote(value, rounds=3):
    """多輪 URL 解碼，防止 %252e%252e 雙重編碼逃逸目錄邊界。"""
    current = value
    for _ in range(rounds):
        decoded = unquote(current)
        if decoded == current:
            break
        current = decoded
    return current


def _normalize_ref_label(raw_label):
    """正規化參考連結標籤，使用 Unicode casefold 並保留反斜線跳脫以對應 CommonMark 定義。"""
    return re.sub(r"\s+", " ", raw_label.strip().casefold())


def _strip_container_prefix(line):
    """以線性時間剝除 blockquote 與清單前綴，防止巢狀容器造成正則回溯或漏檢。"""
    pos = 0
    length = len(line)
    while pos < length:
        # 每層縮排最多允許 3 個空白，符合 CommonMark 區塊容器起點規則。
        ws_end = pos
        while ws_end < length and ws_end - pos < 3 and line[ws_end] == " ":
            ws_end += 1
        if ws_end < length and line[ws_end] == ">":
            pos = ws_end + 1
            if pos < length and line[pos] in " \t":
                pos += 1
            continue
        if ws_end < length and line[ws_end] in "-*+" and ws_end + 1 < length and line[ws_end + 1] in " \t":
            pos = ws_end + 2
            while pos < length and line[pos] in " \t":
                pos += 1
            continue
        digit_end = ws_end
        while digit_end < length and digit_end - ws_end < 9 and "0" <= line[digit_end] <= "9":
            digit_end += 1
        if (
            digit_end > ws_end
            and digit_end + 1 < length
            and line[digit_end] in ".)"
            and line[digit_end + 1] in " \t"
        ):
            pos = digit_end + 2
            while pos < length and line[pos] in " \t":
                pos += 1
            continue
        return line[ws_end:]
    return ""


def _parse_angle_dest(text, lt_idx, no_gt_until=0):
    """解析 <...> 連結目標並快取無閉合 > 邊界，確保重複未閉合標籤維持 O(n)。"""
    n = len(text)
    if lt_idx + 1 < no_gt_until:
        return None, lt_idx, no_gt_until
    k = lt_idx + 1
    while k < n and text[k] not in "\n\r":
        # 不讓尾端反斜線吃掉換行符號，以免跨行誤判。
        if text[k] == "\\" and k + 1 < n and text[k + 1] not in "\n\r":
            k += 2
            continue
        if text[k] == ">":
            return text[lt_idx + 1 : k], k + 1, no_gt_until
        k += 1
    return None, lt_idx, max(no_gt_until, k)


def _skip_optional_title(text, pos, fallback_pos, no_title_until):
    """跳過合法的 inline 連結標題，避免標題內的 ] 提前關閉外層巢狀連結堆疊。"""
    n = len(text)
    t = pos
    if t < n and text[t] == ")":
        return t + 1
    while t < n and text[t] in " \t\r\n":
        t += 1
    if t < n and text[t] == ")":
        return t + 1
    if t >= n or text[t] not in "\"'(":
        return fallback_pos
    opener = text[t]
    closer = ")" if opener == "(" else opener
    if t + 1 < no_title_until[opener]:
        return fallback_pos
    k = t + 1
    while k < n:
        ch = text[k]
        if ch == "\\" and k + 1 < n:
            k += 2
            continue
        # 禁止跨越空白行，避免未閉合引號吞掉後續區塊的危險連結。
        if ch == "\n":
            blank = k + 1
            while blank < n and text[blank] in " \t":
                blank += 1
            if blank < n and text[blank] in "\n\r":
                no_title_until[opener] = max(no_title_until[opener], k)
                return fallback_pos
        if ch == closer:
            after = k + 1
            while after < n and text[after] in " \t\r\n":
                after += 1
            if after < n and text[after] == ")":
                return after + 1
            # 記錄已確認無法構成合法標題的結尾位置，避免重複掃描退化為 O(n^2)。
            no_title_until[opener] = max(no_title_until[opener], k)
            return fallback_pos
        k += 1
    no_title_until[opener] = n
    return fallback_pos


def _parse_inline_dest(text, open_paren_idx, no_gt_until, no_title_until):
    """解析 (...) 連結目標，支援前置空白/換行、尖括號與平衡括號。"""
    n = len(text)
    j = open_paren_idx + 1
    while j < n and text[j] in " \t\r\n":
        j += 1
    if j >= n:
        return None, j, no_gt_until
    if text[j] == "<":
        target, end_idx, no_gt_until = _parse_angle_dest(text, j, no_gt_until)
        if target is None:
            return None, j, no_gt_until
        next_idx = _skip_optional_title(text, end_idx, end_idx, no_title_until)
        return target, next_idx, no_gt_until
    if text[j] == ")":
        return None, j + 1, no_gt_until
    # 刻意不把 \t 視為目標分隔，才能保留 java\tscript: 等控制字元混淆供後續攔截。
    k = j
    paren_depth = 0
    while k < n and text[k] not in " \n\r":
        ch = text[k]
        if ch == "\\" and k + 1 < n and text[k + 1] in "\\()":
            k += 2
            continue
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            if paren_depth == 0:
                return text[j:k], k + 1, no_gt_until
            paren_depth -= 1
        k += 1
    target = text[j:k]
    next_idx = _skip_optional_title(text, k, k, no_title_until)
    return target, next_idx, no_gt_until


def _parse_ref_label(text, open_bracket_idx):
    """解析緊接於 ] 之後的參考標籤 [label]，遇到未跳脫 [ 即中止以維持線性掃描。"""
    n = len(text)
    k = open_bracket_idx + 1
    while k < n:
        ch = text[k]
        if ch == "\\" and k + 1 < n:
            k += 2
            continue
        if ch == "[":
            return None
        if ch == "]":
            return text[open_bracket_idx + 1 : k]
        k += 1
    return None


def _extract_ref_defs(text):
    """抽取含 blockquote/清單容器前綴、跳脫與跨行標籤的參考式定義，並支援次行目標。"""
    ref_defs = {}
    ref_targets = []
    lines = text.splitlines()
    idx = 0
    total = len(lines)
    while idx < total:
        rest = _strip_container_prefix(lines[idx])
        start_idx = idx
        idx += 1
        if not rest.startswith("["):
            continue
        label_parts = []
        label_end = -1
        close_line = ""
        scan_idx = start_idx
        # 支援 CommonMark 跨行標籤，但遇空白行或未跳脫 [ 即中止以維持 O(n) 線性掃描。
        while scan_idx < total:
            cur_line = rest if scan_idx == start_idx else _strip_container_prefix(lines[scan_idx])
            if scan_idx > start_idx and not cur_line.strip():
                idx = scan_idx + 1
                break
            k = 1 if scan_idx == start_idx else 0
            found_open = False
            while k < len(cur_line):
                ch = cur_line[k]
                if ch == "\\" and k + 1 < len(cur_line):
                    k += 2
                    continue
                if ch == "[":
                    found_open = True
                    break
                if ch == "]":
                    label_end = k
                    close_line = cur_line
                    break
                k += 1
            if found_open:
                # 僅在後續行中止時保留該行給外層重試；同行遇 [[ 須前進以免無限迴圈。
                idx = scan_idx if scan_idx > start_idx else start_idx + 1
                break
            part_start = 1 if scan_idx == start_idx else 0
            if label_end != -1:
                label_parts.append(cur_line[part_start:label_end])
                idx = scan_idx + 1
                break
            label_parts.append(cur_line[part_start:])
            scan_idx += 1
            idx = scan_idx
        if label_end == -1 or label_end + 1 >= len(close_line) or close_line[label_end + 1] != ":":
            continue
        raw_label = "\n".join(label_parts)
        if not raw_label.strip():
            continue
        dest_text = close_line[label_end + 2 :].lstrip(" \t")
        if not dest_text and idx < total:
            dest_text = _strip_container_prefix(lines[idx]).lstrip(" \t")
        if not dest_text:
            continue
        if dest_text.startswith("<"):
            target, _, _ = _parse_angle_dest(dest_text, 0)
            if not target:
                continue
        else:
            # 參考定義目標僅在空白或換行停止，保留反斜線與控制字元供後續驗證。
            end = 0
            while end < len(dest_text) and dest_text[end] not in " \r\n":
                end += 1
            target = dest_text[:end]
        label = _normalize_ref_label(raw_label)
        ref_defs.setdefault(label, target)
        ref_targets.append(target)
    return ref_defs, ref_targets


def _extract_bracket_links(text, ref_defs):
    """單趟平衡括號掃描 inline 連結/圖片與參考式圖片，維持嚴格 O(n) 並保留圖片分類。"""
    links = []
    stack = []
    n = len(text)
    i = 0
    no_gt_until = 0
    no_title_until = {'"': 0, "'": 0, "(": 0}
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "[":
            if stack:
                stack[-1][2] = True
            is_image = False
            if i > 0 and text[i - 1] == "!":
                # 確認 ! 前的反斜線數量為偶數，避免將 \! 誤判為圖片標記。
                bs = 0
                j = i - 2
                while j >= 0 and text[j] == "\\":
                    bs += 1
                    j -= 1
                is_image = (bs % 2 == 0)
            stack.append([i, is_image, False])
            i += 1
            continue
        if ch == "]" and stack:
            open_idx, is_image, has_inner_bracket = stack.pop()
            next_idx = i + 1
            if next_idx < n and text[next_idx] == "(":
                target, after_dest, no_gt_until = _parse_inline_dest(
                    text, next_idx, no_gt_until, no_title_until
                )
                if target is not None:
                    links.append((target, is_image, False))
                    i = after_dest
                    continue
                # inline 目標解析失敗時 CommonMark 會退回 shortcut 參考式圖片，不可跳過比對。
                if is_image and ref_defs and not has_inner_bracket:
                    label = _normalize_ref_label(text[open_idx + 1 : i])
                    if label in ref_defs:
                        links.append((ref_defs[label], True, False))
                i = next_idx + 1
                continue
            if is_image and ref_defs:
                if next_idx < n and text[next_idx] == "[":
                    raw_ref = _parse_ref_label(text, next_idx)
                    if raw_ref is not None:
                        if raw_ref:
                            label = _normalize_ref_label(raw_ref)
                            if label in ref_defs:
                                links.append((ref_defs[label], True, False))
                        elif not has_inner_bracket:
                            label = _normalize_ref_label(text[open_idx + 1 : i])
                            if label in ref_defs:
                                links.append((ref_defs[label], True, False))
                        i = next_idx
                        continue
                # 僅在無內層未跳脫括號時切片標籤，確保巢狀 ![ 叢集仍維持線性時間。
                if not has_inner_bracket:
                    label = _normalize_ref_label(text[open_idx + 1 : i])
                    if label in ref_defs:
                        links.append((ref_defs[label], True, False))
            i = next_idx
            continue
        i += 1
    return links


def _scan_html_tags_range(text, start, end, *, parse_comments):
    """在 [start, end) 內單趟掃描 HTML 標籤，並於最外層優先辨識註解邊界避免引號跨出 -->。"""
    search_pos = start
    no_quote = {'"': False, "'": False}
    next_comment = text.find("<!--", search_pos, end) if parse_comments else -1
    while search_pos < end:
        if parse_comments and next_comment != -1 and next_comment < search_pos:
            next_comment = text.find("<!--", search_pos, end)
        # 將標籤搜尋上界限縮在 next_comment；lookahead 只接受空白、/ 或 >，不會跨過 <!-- 邊界，避免每個註解重掃到 end 退化為 O(n^2)。
        tag_end = next_comment if parse_comments and next_comment != -1 else end
        tag_match = HTML_TAG_START_RE.search(text, search_pos, tag_end)
        if not tag_match:
            if parse_comments and next_comment != -1:
                comment_end = text.find("-->", next_comment + 4, end)
                inner_end = end if comment_end == -1 else comment_end
                yield from _scan_html_tags_range(text, next_comment + 4, inner_end, parse_comments=False)
                if comment_end == -1:
                    break
                search_pos = comment_end + 3
                continue
            break
        tag = tag_match.group(1).lower()
        attrs_start = tag_match.end()
        cur = attrs_start
        closed = False
        while cur < end:
            ch = text[cur]
            if ch == ">":
                yield tag, text[attrs_start:cur]
                search_pos = cur + 1
                closed = True
                break
            # 遇到未被引號保護的 < 代表前一個標籤未閉合，直接切換起點以免漏抓後面的危險標籤。
            if ch == "<":
                search_pos = cur
                closed = True
                break
            if ch in ('"', "'") and not no_quote[ch]:
                close_q = text.find(ch, cur + 1, end)
                if close_q == -1:
                    no_quote[ch] = True
                    cur += 1
                    continue
                cur = close_q + 1
                continue
            cur += 1
        if not closed:
            break


def _iter_html_tags(text):
    """單趟掃描 HTML 標籤並保留註解內標籤檢查，避免未閉合 <tag 觸發 O(n^2) 回溯。"""
    yield from _scan_html_tags_range(text, 0, len(text), parse_comments=True)


def _iter_html_attrs(attrs_text):
    """線性掃描 HTML 標籤屬性，避免正則把引號內文字誤判為獨立連結屬性。"""
    pos = 0
    length = len(attrs_text)
    while pos < length:
        while pos < length and (attrs_text[pos].isspace() or attrs_text[pos] == "/"):
            pos += 1
        if pos >= length:
            break
        name_start = pos
        while (
            pos < length
            and not attrs_text[pos].isspace()
            and attrs_text[pos] not in "/="
        ):
            pos += 1
        if pos == name_start:
            # 略過孤立的 '='，確保異常標記仍會單調前進且維持線性時間。
            pos += 1
            continue
        name = attrs_text[name_start:pos].lower()
        while pos < length and attrs_text[pos].isspace():
            pos += 1
        if pos >= length or attrs_text[pos] != "=":
            continue
        pos += 1
        while pos < length and attrs_text[pos].isspace():
            pos += 1
        if pos >= length:
            yield name, ""
            break
        ch = attrs_text[pos]
        if ch in ('"', "'"):
            close_pos = attrs_text.find(ch, pos + 1)
            if close_pos == -1:
                yield name, attrs_text[pos + 1 :]
                break
            yield name, attrs_text[pos + 1 : close_pos]
            pos = close_pos + 1
        else:
            val_start = pos
            # 未加引號的值依 HTML5 僅在空白停止，避免值內殘留引號吞掉後續真實屬性。
            while pos < length and not attrs_text[pos].isspace():
                pos += 1
            yield name, attrs_text[val_start:pos]


def _extract_markdown_links(text):
    """抽取 inline、巢狀外層、參考式、自動連結與 HTML 標籤，並標記危險標籤。"""
    ref_defs, ref_targets = _extract_ref_defs(text)
    links = _extract_bracket_links(text, ref_defs)
    links.extend((target, False, False) for target in ref_targets)
    unsafe_html_found = False

    for match in AUTOLINK_RE.finditer(text):
        links.append((match.group(1), False, False))

    # 不先剝除 HTML 註解，才能抓出藏在 <!-- ... --> 裡的惡意標籤，同時放行純文字用途註解。
    for tag, attrs_text in _iter_html_tags(text):
        if tag in DANGEROUS_HTML_TAGS:
            unsafe_html_found = True
            continue
        if tag not in HTML_LINK_TAGS:
            continue
        for attr, raw_val in _iter_html_attrs(attrs_text):
            if attr not in HTML_LINK_ATTRS:
                continue
            candidates = (
                [item.strip().split()[0] for item in raw_val.split(",") if item.strip()]
                if attr == "srcset"
                else [raw_val]
            )
            is_image = tag == "img" or attr in {"src", "srcset"}
            for candidate in candidates:
                links.append((html.unescape(candidate), is_image, True))

    return links, unsafe_html_found


def _validate_link_target(path, boundary, raw_link, *, is_image=False, from_html=False, allow_external_images=True):
    """驗證單一連結目標，阻擋控制字元混淆、外部圖床偷渡、跨平台跳脫與不存在引用。"""
    if ASCII_CONTROL_RE.search(raw_link):
        return f"{path.name}: unsupported-link"
    deep_raw = _multi_unquote(raw_link)
    if ASCII_CONTROL_RE.search(deep_raw):
        return f"{path.name}: unsupported-link"

    parsed = urlsplit(raw_link)
    if parsed.scheme in {"https", "http", "mailto"}:
        if from_html:
            return f"{path.name}: html-external-link"
        if is_image and not allow_external_images and parsed.scheme in {"https", "http"}:
            return f"{path.name}: external-image"
        return None
    if parsed.scheme or parsed.netloc:
        return f"{path.name}: unsupported-link"

    single_decoded = unquote(parsed.path)
    deep_decoded = _multi_unquote(parsed.path)
    if ASCII_CONTROL_RE.search(deep_decoded):
        return f"{path.name}: unsupported-link"

    boundary_resolved = boundary.resolve()
    # 反斜線在 Windows 會變成目錄分隔，即便未逃逸也非可攜 Markdown 路徑。
    if "\\" in parsed.path or "\\" in deep_decoded:
        normalized = deep_decoded.replace("\\", "/")
        target = (path.parent / normalized).resolve()
        if not target.is_relative_to(boundary_resolved):
            return f"{path.name}: escaped-reference"
        return f"{path.name}: unsupported-link"

    if parsed.path:
        target = (path.parent / single_decoded).resolve()
        deep_target = (path.parent / deep_decoded).resolve()
        # 先核對邊界，不能因為作者機器剛好有那個檔案就把跨目錄相依判成通過。
        if not target.is_relative_to(boundary_resolved) or not deep_target.is_relative_to(boundary_resolved):
            return f"{path.name}: escaped-reference"
        if not target.is_file():
            return f"{path.name}: missing-reference"
    return None


def link_errors(path, boundary, *, allow_external_images=True):
    errors = []
    text = path.read_text()
    links, unsafe_html_found = _extract_markdown_links(text)
    if unsafe_html_found:
        errors.append(f"{path.name}: unsafe-html")
    for raw_link, is_image, from_html in links:
        error = _validate_link_target(
            path,
            boundary,
            raw_link,
            is_image=is_image,
            from_html=from_html,
            allow_external_images=allow_external_images,
        )
        if error:
            errors.append(error)
    return errors


def validate_skill(skill):
    errors = []
    # 先拒絕連結再讀任何內容，避免檢查器自己跟著連結讀到套件以外的檔案。
    if skill.is_symlink():
        return [f"{skill.name}: symlink"]
    for path in sorted(skill.rglob("*")):
        if path.is_symlink():
            errors.append(f"{skill.name}/{path.name}: symlink")
    if errors:
        return errors
    for name in ["SKILL.md", "LICENSE", "NOTICE.md", "references/guide.md"]:
        if not (skill / name).is_file():
            errors.append(f"{skill.name}/{name}: missing-file")
    entry = skill / "SKILL.md"
    if not entry.is_file():
        return errors
    frontmatter_unicode = set()
    try:
        match = re.match(r"\A---\n(.*?)\n---\n", entry.read_text(), re.S)
        if not match:
            raise ValueError("frontmatter")
        # 本套件刻意只用 JSON 引號字串這個 YAML 子集，不自行實作通用 YAML parser。
        fields = {}
        for line in match[1].splitlines():
            key, value = line.split(":", 1)
            if key in fields:
                raise ValueError("duplicate field")
            fields[key] = json.loads(value)
        if set(fields) != {"name", "description", "license"} or any(not isinstance(v, str) or not v.strip() for v in fields.values()):
            raise ValueError("fields")
        # JSON 字串解碼後再掃一次 Unicode，才能抓出 \u202e 跳脫隱藏的木馬指令。
        for value in fields.values():
            for issue in unicode_problems(value):
                frontmatter_unicode.add(issue)
                errors.append(f"{skill.name}/SKILL.md: {issue}")
        name = fields["name"]
        if name != skill.name or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) or len(name) > 64:
            raise ValueError("name")
        if len(fields["description"]) > 1024 or fields["license"] != "MIT":
            raise ValueError("metadata")
    except (ValueError, TypeError):
        errors.append(f"{skill.name}: invalid-frontmatter")
    for path in sorted(skill.rglob("*")):
        if path.is_symlink():
            errors.append(f"{skill.name}/{path.name}: symlink")
            continue
        if not path.is_file():
            continue
        rel = path.relative_to(skill)
        rel_str = rel.as_posix()
        # 純文字 Skill 不允許夾帶可執行檔、腳本副檔名或帶執行位元的檔案。
        if path.suffix.lower() in SKILL_EXECUTABLE_SUFFIXES or (
            path.stat().st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        ):
            errors.append(f"{skill.name}/{rel_str}: executable-file")
        # 先拒絕敏感檔名與偽裝檔名，不為了掃描而讀取檔案內容。
        problems = public_problems(rel, "")
        if not problems:
            try:
                content = path.read_text()
            except UnicodeDecodeError:
                problems = ["unexpected-binary"]
            else:
                problems = public_problems(rel, content)
                if path.suffix == ".md":
                    errors.extend(link_errors(path, skill, allow_external_images=False))
                    if path.name != "NOTICE.md" and re.search(
                        r"dance[- ]stamp|jia[- ]jian[- ]log|patient_id|RECORD_COMPARE\.md",
                        content,
                        re.I,
                    ):
                        errors.append(f"{skill.name}/{path.name}: product-dependency")
        for problem in problems:
            if rel_str == "SKILL.md" and problem in frontmatter_unicode:
                continue
            errors.append(f"{skill.name}/{rel_str}: {problem}")
    return errors


def validate_repository(root):
    errors = []
    for path in sorted(root.rglob("*")):
        if not any(part in IGNORED for part in path.relative_to(root).parts) and path.is_symlink():
            errors.append(f"{path.relative_to(root)}: symlink")
    if errors:
        return errors
    provenance = json.loads((root / "provenance.json").read_text())
    skills = sorted((path for path in (root / "skills").iterdir() if path.is_dir()), key=lambda p: p.name)
    if {p.name for p in skills} != set(provenance["skills"]):
        errors.append("skills: provenance-mismatch")
    license_bytes = (root / "LICENSE").read_bytes()
    if hashlib.sha256(license_bytes).hexdigest() != provenance["sourceLicenseSha256"]:
        errors.append("LICENSE: source-notice-changed")
    for skill in skills:
        errors.extend(validate_skill(skill))
        if (skill / "LICENSE").is_file() and (skill / "LICENSE").read_bytes() != license_bytes:
            errors.append(f"{skill.name}: license-mismatch")
    skill_dirs = {skill.resolve() for skill in skills}
    for path in sorted(root.rglob("*")):
        if any(part in IGNORED for part in path.relative_to(root).parts):
            continue
        if path.is_symlink():
            errors.append(f"{path.relative_to(root)}: symlink")
            continue
        if not path.is_file():
            continue
        # 既有的 skill 目錄已由 validate_skill 完整驗證，避免同一檔案重複回報兩次。
        if any(skill_dir in path.resolve().parents for skill_dir in skill_dirs):
            continue
        relative = path.relative_to(root)
        # 先拒絕敏感檔名，不為了掃描而讀取這些檔案的內容。
        problems = public_problems(relative, "")
        if not problems:
            if is_allowed_asset_png(relative, path):
                continue
            try:
                content = path.read_text()
            except UnicodeDecodeError:
                problems = ["unexpected-binary"]
            else:
                problems = public_problems(relative, content)
                if path.suffix == ".md":
                    errors.extend(link_errors(path, root))
        errors.extend(f"{relative}: {problem}" for problem in problems)
    return errors


def check_one_skill(value):
    # 單一名稱只在套件內尋找；外部副本必須明確指定路徑。
    target = Path(value)
    if not value or value == "." or ".." in target.parts:
        return ["skill: invalid-path"]
    if "/" not in value and "\\" not in value:
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value):
            return ["skill: invalid-name"]
        target = ROOT / "skills" / value
    # resolve 會抹掉連結資訊，須先檢查原始路徑。
    if target.is_symlink():
        return ["skill: symlink"]
    if not target.is_dir():
        return ["skill: missing-directory"]
    return validate_skill(target.resolve())


def json_problem(problem):
    # 檔名也可能含有敏感內容。只保留安全的相對路徑與問題類別。
    path, _, category = problem.rpartition(": ")
    if public_problems(Path(), "/" + path.replace("\\", "/")):
        path = None
    return {"path": path, "category": category}


def main():
    parser = argparse.ArgumentParser(description="Check the skill bundle.", allow_abbrev=False)
    parser.add_argument("--json", action="store_true", help="Write a JSON report to stdout.")
    parser.add_argument("--skill", help="Check one bundled name or an explicit skill directory.")
    args = parser.parse_args()
    try:
        problems = validate_repository(ROOT) if args.skill is None else check_one_skill(args.skill)
    except (OSError, ValueError, KeyError, TypeError):
        if not args.json:
            if args.skill is None:
                raise
            print("Cannot read the selected skill.", file=sys.stderr)
            return 1
        # 例外訊息可能包含本機絕對路徑或檔案內容。
        print(json.dumps({"ok": False, "errors": [{"path": None, "category": "validation-error"}]}))
        return 1
    if args.json:
        print(json.dumps({"ok": not problems, "errors": [json_problem(p) for p in problems]}))
        return int(bool(problems))
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    if args.skill is not None:
        print("Skill check passed.")
        return 0
    print("Bundle check passed: complete skills, local references, notices and public-content patterns. Agent behavior is not certified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
