"""Redaction: one set of rules for history, reports and the files copied for the deep audit.

There are two modes. In ordinary text (logs, commands, properties, YAML) a value after a secret name is replaced
with or without quotes. In source code only quoted values are, so `password: String` and
`password = readFromKeychain()` stay readable. No list of rules finds every secret.
"""
from __future__ import annotations

import re

# Key formats that are recognizable on their own.
SECRET_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,30}PRIVATE KEY(?: BLOCK)?-----[\s\S]*?(?:-----END [A-Z0-9 ]{0,30}PRIVATE KEY(?: BLOCK)?-----|\Z)"
    r"|sk-(?:ant|proj|svcacct|admin|or)-[A-Za-z0-9_\-]{16,}|A(?:KIA|SIA)[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|gl(?:pat|oas|dt|rt|rtr|cbt|ptt|ft|imt|agent|soat|ffct)-[A-Za-z0-9_\-.]{16,}|AIza[A-Za-z0-9_\-]{30,}|ya29\.[A-Za-z0-9_\-.]{16,}|1//0[A-Za-z0-9_\-]{20,}|GOCSPX-[A-Za-z0-9_\-]{16,}"
    r"|xox[a-z]-[A-Za-z0-9\-]{10,}|xapp-[A-Za-z0-9\-]{10,}|npm_[A-Za-z0-9]{30,}|pypi-[A-Za-z0-9_\-]{30,}|hooks\.slack\.com/services/[A-Za-z0-9/]+"
    # Short prefixes count only at the start of a word, or after an escape such as \n or %3D.
    r"|(?:(?<![A-Za-z0-9])|(?<=\\[nrt])|(?<=%[0-9A-F]{2}))(?:sk-[A-Za-z0-9_\-]{16,}|[sr]k_(?:live|test)_[A-Za-z0-9]{10,}|hf_[A-Za-z0-9]{30,}|SG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}"
    r"|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}(?:\.[A-Za-z0-9_\-]*)?)"
)
MARK = "[REDACTED]"
_SURROGATE_RE = re.compile("[\ud800-\udfff]")
_PASSWORD = r"(?:pass(?:word|wd|phrase|code)(?:[_-]?encrypted)?|(?:store|key)[_-]?pass|_pass|(?<![A-Za-z])pwd)"
_OTHER = (r"(?:secret(?:[_-]?(?:key|access[_-]?key))?|api[_-]?key(?:[_-]?(?:key|content))?|key[_-]?content|(?:access|account|private|encryption)[_-]?key"
          r"|signing[_.-]?(?:in[_-]?memory[_-]?)?key|token|credentials?|authorization|(?:[_-]|(?<=[a-z]))base64|fastlane_session)")
_NAME = f"(?:{_PASSWORD}|{_OTHER})"
SECRET_NAME_RE = re.compile(_NAME + r"$", re.I)
_NAMED = re.compile(_NAME, re.I)
_PASSWORD_END = re.compile(_PASSWORD + r"$", re.I)
# A quoted value, also inside a string that is itself escaped: "x", 'x', \"x\", "\"x\"".
_QUOTED = r"""(?P<v>(?P<q>["'])(?:\\[^\n]|(?!(?P=q))[^\\\n]){1,2000}(?P=q)|(?P<e>\\+)(?P<r>["'])(?:(?!(?P=e)(?P=r))[^\n]){1,2000}?(?P=e)(?P=r))"""
_ANY = r"""(?P<v>\\?"[^"\n]*"|\\?'[^'\n]*'|\\?["']?[^\s"']+)"""  # quoted, or up to the next space


def _rule(prefix: str, value: str, flags=re.I, tail: str = ""):
    opened = r'(?:@|""(?="))?' if value is _QUOTED else ""  # Objective-C @"x", and triple quotes on one line
    return re.compile(f"(?P<p>{prefix}{opened}){value}{tail}", flags)


_CLOSE = r"\\*[\"'`]?\]?"  # what may follow the name: `"password":`, `x["password"] =`
_TYPE_NOTE = r":[ \t]{0,3}[\w.]{1,60}(?:<[\w.,<>? ]{0,60}>)?[?!]?[ \t]{0,3}="  # `: String? =`
_IN_BOTH = [  # (rule, kind of value): for text and for source code
    (_rule(rf"(?P<n>{_NAME}){_CLOSE}\s{{0,20}}(?:{_TYPE_NOTE}|=>|[:=]|\bto\b)\s{{0,20}}", _QUOTED), "quoted"),
    (_rule(rf"(?P<n>{_NAME})\.set\(\s?", _QUOTED), "quoted"),
    (_rule(rf"(?P<n>{_PASSWORD})(?:[ \t]{{1,3}}|\()", _QUOTED), "quoted"),  # storePassword "x", storePassword("x")
    (_rule(rf"\b(?:buildConfigField|resValue|\w*header|setRequestProperty|put\w*|setProperty|environment|env|property)\b[^\n]{{0,120}}?(?P<n>{_NAME})\\*[\"']\s{{0,5}},\s{{0,5}}", _QUOTED), "quoted"),
    (_rule(rf"(?P<n>{_NAME})\\*[\"']\s{{0,40}},?\s{{0,40}}\\*[\"']?(?:android:)?value\\*[\"']?\s{{0,20}}[:=]\s{{0,20}}", _QUOTED), "quoted"),  # {"name": "password", "value": "x"}
    (_rule(rf"(?P<n>{_NAME})[^\n]{{0,120}}?(?:\?:|\?\?|\|\|)\s{{0,5}}", _QUOTED), "quoted"),  # getenv("PASSWORD") ?: "x"
    (_rule(r"\bauthorization\\*[\"']?\s?[:=,]\s?\\*[\"']?(?:bearer|basic|token|digest)\s+", r"(?P<v>[^\s\"',\\]+|\\\([^\n\"']*)"), "header"),
    (_rule(r"\bbearer\s", r"(?P<v>(?=[A-Za-z0-9+/=._~\-]{0,200}[0-9+/=])[A-Za-z0-9+/=._~\-]{16,})"), "header"),
    (_rule(r"\bbasic\s", r"(?P<v>(?=[A-Za-z0-9+/]{0,200}[A-Z])(?=[A-Za-z0-9+/]{0,200}[a-z])(?=[A-Za-z0-9+/]{0,200}[0-9+=])[A-Za-z0-9+/]{16,}={0,2}(?![\w.+/=\-]))"), "header"),
    (_rule(r"\b(?:set-)?cookie\\*[\"']?\s?:\s?\\*[\"']?", r"(?P<v>[\w.%\-]{1,100}=[^\n\"']+)"), "header"),
    (_rule(r"://[^/\s:@\"']{0,80}:", r"(?P<v>[^/\s\"']{1,300})", tail=r"(?=@[^/\s\"'@])"), "header"),
    (_rule(r"://", r"(?P<v>[^/\s:@\"']{16,300})", tail="(?=@)"), "header"),
    (_rule(r"[?&](?:x-(?:amz|goog)-signature|sig|signature)=", r"(?P<v>[^&\s\"']{8,})"), "header"),
    # Options whose value follows a space: --password x, -storepass x, --ks-pass pass:x, unlock-keychain -p x
    (_rule(r"(?<!\S)--?[\w.\-]{0,40}(?:pass(?:word|wd|phrase)|(?:store|key)pass|(?<![A-Za-z])pass|secret|token|api-?key)(?:[ \t]|=)(?:pass:)?", "(?!-)" + _ANY), "option"),
    (_rule(r"\b(?:unlock-keychain|create-keychain|sshpass|set-key-partition-list)\b[^\n|;&]{0,80}?\s-[pk]\s?", _ANY, 0), "option"),
    (_rule(r"\baltool\b[^\n|;&]{0,300}?[ \t]-p[ \t]+", _ANY, 0), "option"),
    (_rule(r"\bsecurity[ \t]+import\b[^\n|;&]{0,300}?[ \t]-P[ \t]*", _ANY, 0), "option"),
    (_rule(r"[ \t]-pass(?:in|out)?[ \t]+pass:", _ANY, 0), "option"),
    (_rule(r"\bgh[ \t]+secret[ \t]+set\b[^\n|;&]{0,200}?[ \t](?:--body|-b)(?:=|[ \t]+)", _ANY, 0), "option"),
    (_rule(r"\bcurl\b[^\n]{0,300}?[ \t](?:-b|--cookie)(?:=|[ \t]+)", r"(?P<v>\"[^\"\n=]*=[^\"\n]*\"|'[^'\n=]*=[^'\n]*'|[^\s\"'=]+=[^\s\"']+)", 0), "option"),
    (_rule(r"\bcurl\b[^\n]{0,300}?[ \t]-u[\"']?[^\s:\"']{1,80}:", r"(?P<v>[^\s\"']+)", 0), "option"),
    (_rule(r"(?<!\S)(?:-u|--user)[ =][\"']?(?!\d+:\w+(?:\s|$))[^\s:\"']{1,80}:", r"(?P<v>[^\s\"']+)", 0), "option"),
]
_IN_TEXT = [
    (re.compile(rf"^(?P<p>(?P<i>[ \t]*)(?:- )?[\w.\-]{{0,60}}{_NAME}[\"']?:[ \t]*[|>][+\-]?[ \t]*\n)(?P<v>(?:(?P=i)[ \t]+[^\n]*(?:\n|\Z)){{1,200}})", re.I | re.M), "block"),  # YAML text block
    (re.compile(rf"(?P<p>(?P<n>{_NAME}){_CLOSE}[ \t]{{0,20}}(?P<s>[:=])[ \t]{{0,20}})(?P<v>[^\s\"']+)", re.I), "plain"),
    (_rule(rf"(?P<n>{_NAME}){_CLOSE}[ \t]{{0,20}}[:=][ \t]{{0,20}}\\*[\"']", r"(?P<v>[^\s\"'\\][^\n\"']*)(?![^\n]*[\"'])"), "open"),  # a quote that is not closed on its line
    (re.compile(r"(?P<p>\b[A-Z0-9_]*_(?:TOKEN|SECRET|API_?KEY)=)(?P<v>(?=[^\s\"']*\d)(?=[^\s\"']*[A-Za-z])[^\s\"'&;,]{4,})"), "option"),
    (_rule(rf"<[^<>\n]{{0,120}}(?P<n>{_NAME})[\"']?\s?>\s{{0,80}}", r"(?P<v>[^<\s][^<]{0,2000})", tail="(?=</)"), "xml"),
    (_rule(rf"(?P<n>{_NAME})</key>\s{{0,40}}<string>", r"(?P<v>[^<]{1,2000})", tail="(?=<)"), "xml"),
    (_rule(r"\blogin\s{1,5}\S{1,100}\s{1,5}password[ \t]+", r"(?P<v>\S+)"), "option"),  # .netrc
]
_HINT = re.compile(r"pass|pwd|cookie|secret|token|key|credential|authorization|bearer|basic|://|-u|--user\s|altool|security|curl|base64|session|signature|[?&]sig=", re.I)

# --------------------------------------------------------- values that are no secrets
_REFERENCE = re.compile(r"\$\{\{?[^{}\n]*\}{0,2}|\$\([^)\n]*\)?|\$[A-Z_][A-Z0-9_]*|\\\([^\n]*|\{(?:env|file):[^}\n]*\}|@(?:env|keychain):\S+|%[A-Z_]+%|<[\w .\-]+>")
_VARIABLE = re.compile(r"\$[A-Za-z_][\w.]*|\{\w*\}|%[@sd]")  # string templates of a programming language
_CALL = re.compile(r"[A-Za-z_][\w.]*(?:[(\[]|\(\)[;,)]*)")  # `System.getenv(`: the value was cut at the quote
_WORDS = {"it", "is", "the", "a", "an", "to", "and", "or", "in", "for", "of", "see", "must", "should", "never", "always", "use", "ask", "this", "that", "not", "if", "when", "expected", "required", "invalid", "missing", "header",
          "null", "true", "false", "none", "nil", "undefined", "empty", "yes", "no", "optional", "wrong", "incorrect", "failed"}
_BASIC_TYPE = re.compile(r"(?:kotlin\.)?(?:String|CharSequence|CharArray|ByteArray|Int|Long|Boolean|Bool|Data|Any|Object|Unit|Void|List|Set|Map|Array)(?:<[\w.,<>? ]{0,80}>)?[?!]?(?=[\s,);={\]]|$)")
_TYPE = re.compile(r"[A-Z][A-Za-z]*(?:<[\w.,<>? ]{0,80}>)?[?!]?(?=[\s,);={\]]|$)")
_CODE_BEFORE = re.compile(r"(?:[(,]|\b(?:val|var|let|fun|func|private|public|internal|override)\b)[^\n]*$")
_CODE_AFTER = re.compile(r"[A-Z][A-Za-z<>.]*[?!]?(?:[?!,)]|[ \t]*[={])")
_TASK = re.compile(r"(?:test|assemble|compile|lint|build|check|detekt|ktlint|connected|install|bundle|link|publish|clean|generate|process|merge|package|transform|verify|record|run|kapt|ksp|jvm|ios|android|debug|release|all)(?![a-z0-9])[A-Z]?\w*")
_SENTENCE = re.compile(r"[A-Za-z][a-z']*(?: [A-Za-z']+[.,!?:]?){2,}")
_FIELD = re.compile(r"[A-Za-z]+(?:[_\-. ][A-Za-z]+)*")


def _task_path(m) -> bool:
    """`:feature:password:lintDebug` and `feature:password:lintDebug` are Gradle tasks, not a password."""
    text, at = m.string, m.start("n")
    start = max(0, at - 200)
    before = re.split(r"[\s\"'`(\[,]", text[start:at])[-1]
    value = m["v"].rstrip(".,;:)`]")
    if m["p"].rstrip()[-1:] != ":" or m["p"][-1:] != ":" or not re.fullmatch(r"[\w.\-]+(?::[\w.\-]+)*", value):
        return False
    if before.startswith(":"):
        return True
    line = text[max(start, text.rfind("\n", start, at) + 1): at]
    return re.search(r"\bgradlew?\b[^|;&]*$", line) is not None or _TASK.fullmatch(value.rsplit(":", 1)[-1]) is not None


def _harmless(m, kind: str, code: bool) -> bool:
    value = m["v"]
    bare = value.strip("\\\"'")
    if not bare.strip() or MARK in bare or not bare.strip("*") or _REFERENCE.fullmatch(bare) or (code and _VARIABLE.fullmatch(bare)):
        return True
    if kind == "option":
        return bare.lower() in _WORDS and value == bare
    if kind in ("header", "block"):
        return False
    password = _PASSWORD_END.search(m["n"]) is not None
    if kind == "xml":
        return (not password and len(bare) < 4) or (m["p"].startswith("<string") and " " in bare.strip())
    if kind in ("quoted", "open"):
        return not password and (len(bare) < 8 or _SENTENCE.fullmatch(bare) is not None or (_FIELD.fullmatch(bare) is not None and re.search(_NAME, bare, re.I) is not None))
    word = bare.rstrip(".,;:)")
    if not word.strip("|>+-@") or word.lower() in _WORDS or _CALL.fullmatch(bare) or re.fullmatch(r"0x[0-9a-fA-F]{8}", word) or _task_path(m):
        return True
    if m["n"][-3:].lower() == "pwd" and bare[0] in "/~.$":
        return True  # the working directory
    if m["s"] == ":":
        text, at = m.string, m.start("v")
        if _BASIC_TYPE.match(text, at):
            return True
        line = text[max(0, text.rfind("\n", 0, m.start()) + 1, m.start() - 200): m.start()]
        if _TYPE.match(text, at) and (_CODE_BEFORE.search(line) or _CODE_AFTER.match(text, at)):
            return True
    if password:
        return False
    word = re.split("[,;&]", bare)[0]
    return len(word) < 8 or word.isdigit() or (m["s"] == ":" and len(word) < 20 and re.fullmatch(r"[a-z\-_/.]+", word) is not None)


def redact(text, code: bool = False) -> str:
    """Replace secrets, and half characters that cannot be written as UTF-8. Always redact before cutting.
    The number of lines does not change."""
    text = _SURROGATE_RE.sub("\ufffd", text) if isinstance(text, str) else ""
    text = SECRET_RE.sub(lambda m: MARK + "\n" * m[0].count("\n"), text)
    if not _HINT.search(text):
        return text
    named = _NAMED.search(text) is not None  # most files have no such name; the rules that need one are slow together
    for rx, kind in _IN_BOTH if code else _IN_BOTH + _IN_TEXT:
        if not named and ("n" in rx.groupindex or kind == "block"):
            continue
        def mask(m, kind=kind):
            if _harmless(m, kind, code):
                return m[0]
            value = m["v"]
            if kind == "block":
                return m["p"] + re.sub(r"[^\s][^\n]*", MARK, value)
            keep = ""
            if kind == "plain" and not _PASSWORD_END.search(m["n"]):  # `?token=x&page=2`, `AccountKey=x;Name=y`
                keep = value[len(re.split("[,;&]", value)[0]):]
            quote = re.match(r"\\*[\"']", value)
            quote = quote[0] if quote else ""
            return f"{m['p']}{quote}{MARK}{quote}{keep}" + "\n" * value.count("\n")
        text = rx.sub(mask, text)
    return text


def redact_all(value, name: str = ""):
    """redact() for every string of a JSON value. A value stored under a secret name is a secret."""
    if isinstance(value, str):
        return MARK if value and SECRET_NAME_RE.search(name) else redact(value)
    if isinstance(value, dict):
        named = next((v for k, v in value.items() if str(k).lower() in ("name", "key") and isinstance(v, str)), "")  # {"name": "password", "value": "x"}
        return {redact(str(k)): redact_all(v, named if str(k).lower() == "value" else str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_all(v, name) for v in value]
    if isinstance(value, (int, float)) and not isinstance(value, bool) and _PASSWORD_END.search(name):
        return MARK
    return value
