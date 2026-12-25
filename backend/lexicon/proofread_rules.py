"""Compiled regex proofreading rules separated cleanly by written/general vs colloquial HK spoken vs English."""

from __future__ import annotations

import re

# Safe for BOTH Hong Kong Spoken Cantonese and Formal HK Written Traditional Chinese
HK_GENERAL_TYPO_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Common Cantonese phonetic ASR confusions (real-world HK speech)
    (re.compile(r"約會員(?=[覺傾食行玩睇好唔])"), "約會完"),
    (re.compile(r"(?<=[去來嚟肯想會])附約"), "赴約"),
    (re.compile(r"附約(?=[嘅時前之])"), "赴約"),
    (re.compile(r"遊覽(?=(?:量|數|人次|人數|次數|率|嘅\s*(?:Post|post|帖|文|片|影片|Reel|Shorts|網頁|網站)))"), "瀏覽"),
    (re.compile(r"(?<=[萬千百幾多])遊覽(?=[嘅量數人])"), "瀏覽"),
    (re.compile(r"證明自己(?:嘅|係)?(?:優料|有了)"), "證明自己有料"),
    (re.compile(r"(?<=[好真係其實算夠])優料"), "有料"),
    (re.compile(r"(?<=[填問講睇食做搵買去返畀俾])翻(?=[一嚟去出過個句]|$)"), "返"),
    (re.compile(r"(?<=[就都成日會好易容易令人])唔以為"), "誤以為"),
    (re.compile(r"(?<=[喺係上睇用開玩最近])Thread(?![sS])"), "Threads"),
    (re.compile(r"(?<=[最近睇開玩])thread(?![sS])"), "Threads"),
    # Frequent Chinese/Cantonese typo & homophone fixes
    (re.compile(r"交待"), "交代"),
    (re.compile(r"再接再勵"), "再接再厲"),
    (re.compile(r"按步就班"), "按部就班"),
    (re.compile(r"直接了當"), "直截了當"),
    (re.compile(r"一如既住"), "一如既往"),
    (re.compile(r"計晝"), "計劃"),
    (re.compile(r"跟本"), "根本"),
    (re.compile(r"大慨"), "大概"),
    (re.compile(r"因該"), "應該"),
    (re.compile(r"既燃"), "既然"),
    (re.compile(r"必需要"), "必須要"),
    (re.compile(r"必需求"), "必須"),
    (re.compile(r"帳單"), "賬單"),
    (re.compile(r"渡假"), "度假"),
    (re.compile(r"年青人"), "年輕人"),
    (re.compile(r"份量"), "分量"),
    (re.compile(r"以經"), "已經"),
    (re.compile(r"所胃"), "所謂"),
    (re.compile(r"唔好意司"), "唔好意思"),
    (re.compile(r"莫明其妙"), "莫名其妙"),
    (re.compile(r"無可厚菲"), "無可厚非"),
    (re.compile(r"迫不急待"), "迫不及待"),
    (re.compile(r"不可思意"), "不可思議"),
    (re.compile(r"不約而童"), "不約而同"),
    (re.compile(r"半途而費"), "半途而廢"),
    (re.compile(r"心照不先"), "心照不宣"),
    (re.compile(r"事半功培"), "事半功倍"),
    (re.compile(r"得心應首"), "得心應手"),
    (re.compile(r"循序漸近"), "循序漸進"),
    (re.compile(r"一舉兩徳"), "一舉兩得"),
    (re.compile(r"名副其室"), "名副其實"),
    (re.compile(r"精益求青"), "精益求精"),
    (re.compile(r"顯而易件"), "顯而易見"),
]

# Colloquial Cantonese particle / lexical fixes (applied ONLY in spoken Cantonese mode)
HK_SPOKEN_COLLOQUIAL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"將左(?=餐|份|張|個|條|件|支|杯|碗|碟|本|部)"), "將嗰"),
    (re.compile(r"睇左"), "睇咗"),
    (re.compile(r"食左"), "食咗"),
    (re.compile(r"去左"), "去咗"),
    (re.compile(r"做左"), "做咗"),
    (re.compile(r"買左"), "買咗"),
    (re.compile(r"講左"), "講咗"),
    (re.compile(r"變左"), "變咗"),
    (re.compile(r"寫左"), "寫咗"),
    (re.compile(r"用左"), "用咗"),
    (re.compile(r"搵左"), "搵咗"),
    (re.compile(r"問左"), "問咗"),
    (re.compile(r"聽左"), "聽咗"),
    (re.compile(r"飲左"), "飲咗"),
    (re.compile(r"拍左"), "拍咗"),
    (re.compile(r"試左"), "試咗"),
    (re.compile(r"畀左"), "畀咗"),
    (re.compile(r"俾左"), "俾咗"),
    (re.compile(r"無問題"), "冇問題"),
]

# Combined compatibility list
BUILTIN_HK_PROOFREAD_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    *HK_GENERAL_TYPO_PATTERNS,
    *HK_SPOKEN_COLLOQUIAL_PATTERNS,
]

# High-precision English ASR proofreading rules (contractions, casing, typos, tech/HK proper nouns)
EN_PROOFREAD_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Contractions missing apostrophes
    (re.compile(r"\bdont\b", re.I), "don't"),
    (re.compile(r"\bcant\b", re.I), "can't"),
    (re.compile(r"\bwont\b", re.I), "won't"),
    (re.compile(r"\bdidnt\b", re.I), "didn't"),
    (re.compile(r"\bdoesnt\b", re.I), "doesn't"),
    (re.compile(r"\bisnt\b", re.I), "isn't"),
    (re.compile(r"\barent\b", re.I), "aren't"),
    (re.compile(r"\bwasnt\b", re.I), "wasn't"),
    (re.compile(r"\bwerent\b", re.I), "weren't"),
    (re.compile(r"\bhavent\b", re.I), "haven't"),
    (re.compile(r"\bhasnt\b", re.I), "hasn't"),
    (re.compile(r"\bhadnt\b", re.I), "hadn't"),
    (re.compile(r"\bwouldnt\b", re.I), "wouldn't"),
    (re.compile(r"\bcouldnt\b", re.I), "couldn't"),
    (re.compile(r"\bshouldnt\b", re.I), "shouldn't"),
    (re.compile(r"\bim\b", re.I), "I'm"),
    (re.compile(r"\bive\b", re.I), "I've"),
    (re.compile(r"\byoure\b", re.I), "you're"),
    (re.compile(r"\btheyre\b", re.I), "they're"),
    (re.compile(r"\bweve\b", re.I), "we've"),
    (re.compile(r"\byouve\b", re.I), "you've"),
    (re.compile(r"\btheyve\b", re.I), "they've"),
    (re.compile(r"\bthats\b", re.I), "that's"),
    (re.compile(r"\btheres\b", re.I), "there's"),
    (re.compile(r"\bwhats\b", re.I), "what's"),
    (re.compile(r"\bheres\b", re.I), "here's"),
    (re.compile(r"\bwhos\b", re.I), "who's"),
    (re.compile(r"\blets\s+(?=go|see|get|do|make|try|talk|check|start)\b", re.I), "let's "),
    # Standalone pronoun I
    (re.compile(r"\bi\b"), "I"),
    (re.compile(r"\bi'(m|ve|ll|d)\b"), r"I'\1"),
    # Common spelling / ASR typos
    (re.compile(r"\balot\b", re.I), "a lot"),
    (re.compile(r"\bdefinately\b", re.I), "definitely"),
    (re.compile(r"\bseperate\b", re.I), "separate"),
    (re.compile(r"\brecieve\b", re.I), "receive"),
    (re.compile(r"\boccured\b", re.I), "occurred"),
    (re.compile(r"\buntill\b", re.I), "until"),
    (re.compile(r"\bbecuase\b", re.I), "because"),
    (re.compile(r"\bteh\b", re.I), "the"),
    (re.compile(r"\bgoverment\b", re.I), "government"),
    (re.compile(r"\benviroment\b", re.I), "environment"),
    # Popular brand / HK proper noun casing
    (re.compile(r"\bchatgpt\b", re.I), "ChatGPT"),
    (re.compile(r"\bopenai\b", re.I), "OpenAI"),
    (re.compile(r"\byoutube\b", re.I), "YouTube"),
    (re.compile(r"\biphone\b", re.I), "iPhone"),
    (re.compile(r"\bipad\b", re.I), "iPad"),
    (re.compile(r"\bmacos\b", re.I), "macOS"),
    (re.compile(r"\bios\b", re.I), "iOS"),
    (re.compile(r"\btiktok\b", re.I), "TikTok"),
    (re.compile(r"\binstagram\b", re.I), "Instagram"),
    (re.compile(r"\blinkedin\b", re.I), "LinkedIn"),
    (re.compile(r"\bgithub\b", re.I), "GitHub"),
    (re.compile(r"\bwhatsapp\b", re.I), "WhatsApp"),
    (re.compile(r"\bwechat\b", re.I), "WeChat"),
    (re.compile(r"\bhong\s+kong\b", re.I), "Hong Kong"),
]

BUILTIN_EN_PROOFREAD_PATTERNS = EN_PROOFREAD_PATTERNS
