import re
from typing import Literal

LanguageCode = Literal["en", "hi", "hinglish", "ta", "kn"]
SUPPORTED_LANGUAGES: tuple[LanguageCode, ...] = ("en", "hi", "hinglish", "ta", "kn")

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_KANNADA_RE = re.compile(r"[\u0C80-\u0CFF]")

_HINGLISH_MARKERS = frozenset(
    {
        "haan",
        "han",
        "nahi",
        "nahin",
        "kal",
        "parso",
        "aaj",
        "subah",
        "dopahar",
        "shaam",
        "sham",
        "bhej",
        "bhejo",
        "kardo",
        "karo",
        "galat",
        "paas",
        "sahi",
        "chahiye",
        "ghar",
        "bhaiya",
        "paise",
        "abhi",
        "pagal",
        "bekaar",
        "dimaag",
        "khao",
        "kyun",
        "kya",
        "hai",
        "tha",
        "toh",
        "lunga",
        "lungi",
        "wapas",
        "jao",
        "jeeta",
        "batao",
        "accha",
        "mein",
        "karta",
        "hoon",
        "theek",
        "band",
        "kar",
        "sakta",
        "phir",
        "pehle",
        "maine",
        "kiya",
        "kaun",
        "bhejna",
    }
)

_ROMAN_TAMIL_MARKERS = frozenset(
    {
        "vanakkam",
        "naalai",
        "nalai",
        "marunaal",
        "kaalai",
        "kalai",
        "madhiyam",
        "madiyam",
        "maalai",
        "malai",
        "aam",
        "aama",
        "sari",
        "seri",
        "vendam",
        "venam",
        "mugavari",
        "thappu",
        "anuppunga",
        "annuppunga",
        "vaanga",
        "vanga",
        "panam",
        "illa",
        "illai",
        "mannikkavum",
        "niruthu",
        "niruthunga",
        "nyayiru",
        "kedaikuma",
        "panren",
        "pannuren",
    }
)

_ROMAN_KANNADA_MARKERS = frozenset(
    {
        "namaskara",
        "naale",
        "nale",
        "naaliddu",
        "naliddu",
        "ivattu",
        "beligge",
        "madhyana",
        "madhyahna",
        "sanje",
        "haudu",
        "houdu",
        "howdu",
        "khandita",
        "beda",
        "bedaa",
        "vilasa",
        "kalisi",
        "kalisiri",
        "banni",
        "barri",
        "hana",
        "duddu",
        "nillisi",
        "bhanuvara",
        "ravivara",
        "maadi",
        "madiri",
        "beku",
        "dayavittu",
        "kannadadalli",
        "mathadi",
        "maatadi",
        "hattira",
    }
)

_LANG_NAME_TO_CODE: dict[str, LanguageCode] = {
    "en": "en",
    "english": "en",
    "angrezi": "en",
    "hi": "hi",
    "hindi": "hi",
    "hinglish": "hinglish",
    "ta": "ta",
    "tamil": "ta",
    "tamizh": "ta",
    "kn": "kn",
    "kannada": "kn",
}

_LANGUAGE_TOKEN_RE = re.compile(
    r"\b(kannada|tamil|tamizh|hindi|hinglish|english|angrezi)\b", re.IGNORECASE
)
_NEGATED_LANGUAGE_RE = re.compile(
    r"\b(?:not|no|don'?t|do\s+not|cannot|can'?t|stop|instead\s+of|rather\s+than)\s+"
    r"(?:in\s+|speak\s+|use\s+|understand\s+|know\s+)?"
    r"(kannada|tamil|tamizh|hindi|hinglish|english|angrezi)\b",
    re.IGNORECASE,
)
_LANGUAGE_SWITCH_PHRASE_RE = re.compile(
    r"(?:"
    r"^\s*(?:in\s+|please\s+|plz\s+)*(kannada|tamil|tamizh|hindi|hinglish|english|angrezi)(?:\s+(?:please|plz|only))?\s*[!?.]*\s*$"
    r"|(?:continue|switch|change|talk|speak|chat|reply|respond|write|message|communicate|proceed|converse|move|use|prefer|want)"
    r"(?:\s+(?:this|the|our|my|your))?(?:\s+(?:conversation|chat|discussion|messages|replies|language))?"
    r"(?:\s+(?:in|to|into|with))?\s+(kannada|tamil|tamizh|hindi|hinglish|english|angrezi)\b"
    r"|\b(?:in|to)\s+(kannada|tamil|tamizh|hindi|hinglish|english|angrezi)\s*(?:please|plz|only|[!?.]*$)"
    r"|\b(kannada|tamil|tamizh|hindi|hinglish|english|angrezi)\s+(?:please|plz|only|mein|me|la|il|dalli|alli)\b"
    r")",
    re.IGNORECASE,
)


def detect_explicit_script_or_marker_language(text: str) -> LanguageCode | None:
    """Return a language code only when unmistakable script or Romanized markers appear."""
    if _KANNADA_RE.search(text):
        return "kn"
    if _TAMIL_RE.search(text):
        return "ta"
    if _DEVANAGARI_RE.search(text):
        return "hi"
    tokens = set(re.findall(r"[a-zA-Z]+", text.lower()))
    if tokens & _ROMAN_KANNADA_MARKERS:
        return "kn"
    if tokens & _ROMAN_TAMIL_MARKERS:
        return "ta"
    if tokens & _HINGLISH_MARKERS:
        return "hinglish"
    return None


def detect_language_switch_request(text: str) -> LanguageCode | None:
    """
    Detect an explicit request to switch/continue the conversation in Kannada, Tamil,
    Hindi, Hinglish, or English while ignoring address place names like 'Tamil Nadu'.
    """
    stripped = text.strip()
    if not stripped:
        return None

    # Native-script explicit switch commands or standalone language names
    if re.search(r"ಕನ್ನಡ(?:ದಲ್ಲಿ)?(?:\s*(?:ಮಾತಾಡಿ|ಮಾತನಾಡಿ|ಮುಂದುವರಿಸಿ|ಬೇಕು|ದಯವಿಟ್ಟು))?", stripped):
        if re.fullmatch(r"\s*ಕನ್ನಡ\s*[!?.]*\s*", stripped) or any(
            k in stripped for k in ("ಕನ್ನಡದಲ್ಲಿ", "ಮಾತಾಡಿ", "ಮಾತನಾಡಿ", "ಮುಂದುವರಿಸಿ", "ಕನ್ನಡ ಬೇಕು")
        ):
            return "kn"
    if re.search(r"தமிழ்|தமிழில்", stripped):
        if re.fullmatch(r"\s*தமிழ்\s*[!?.]*\s*", stripped) or any(
            k in stripped for k in ("தமிழில்", "பேசுங்கள்", "தொடரவும்", "தமிழ் வேண்டும்")
        ):
            return "ta"
    if re.search(r"हिन्दी|हिंदी", stripped):
        if re.fullmatch(r"\s*(?:हिन्दी|हिंदी)\s*[!?.]*\s*", stripped) or any(
            k in stripped for k in ("हिंदी में", "हिन्दी में", "बात करें", "जारी रखें")
        ):
            return "hi"

    # Mask geographical/place names so addresses like "Tamil Nadu" never trigger a switch
    sanitized = re.sub(r"\btamil\s*nadu\b", " ", stripped, flags=re.IGNORECASE)
    sanitized = re.sub(
        r"\b(?:hindi|english|kannada|tamil)\s+(?:nagar|colony|road|street|rd|st|bhavan|chowk|school|college)\b",
        " ",
        sanitized,
        flags=re.IGNORECASE,
    )
    # Remove negated language mentions ("not Tamil, speak in Kannada")
    sanitized = _NEGATED_LANGUAGE_RE.sub(" ", sanitized)

    matches = [m for m in _LANGUAGE_SWITCH_PHRASE_RE.finditer(sanitized)]
    if matches:
        last_match = matches[-1]
        for grp in last_match.groups():
            if grp:
                code = _LANG_NAME_TO_CODE.get(grp.lower())
                if code:
                    return code

    # Fallback: explicit mention of "language" alongside a language name ("language kannada")
    if re.search(r"\blanguage\b", sanitized, flags=re.IGNORECASE):
        tokens = _LANGUAGE_TOKEN_RE.findall(sanitized)
        if tokens:
            code = _LANG_NAME_TO_CODE.get(tokens[-1].lower())
            if code:
                return code

    return None


def detect_language(text: str, fallback: str | None = "en") -> LanguageCode:
    """Detect script/language among en, hi, hinglish, ta, and kn (including Romanized forms)."""
    switch_lang = detect_language_switch_request(text)
    if switch_lang is not None:
        return switch_lang
    explicit = detect_explicit_script_or_marker_language(text)
    if explicit is not None:
        return explicit
    if fallback in SUPPORTED_LANGUAGES:
        return fallback  # type: ignore[return-value]
    return "en"


def normalize_initial_language(preferred_language: str | None) -> LanguageCode:
    if preferred_language is None:
        return "en"
    cleaned = preferred_language.strip().lower()
    if cleaned in _LANG_NAME_TO_CODE:
        return _LANG_NAME_TO_CODE[cleaned]
    if cleaned in SUPPORTED_LANGUAGES:
        return cleaned  # type: ignore[return-value]
    return "en"


def reply_matches_language_script(reply_text: str, language: LanguageCode) -> bool:
    """Verify that a generated reply uses the expected script for the active language."""
    if not reply_text or not reply_text.strip():
        return False
    if language == "kn":
        return bool(_KANNADA_RE.search(reply_text)) and not (
            _TAMIL_RE.search(reply_text) or _DEVANAGARI_RE.search(reply_text)
        )
    if language == "ta":
        return bool(_TAMIL_RE.search(reply_text)) and not (
            _KANNADA_RE.search(reply_text) or _DEVANAGARI_RE.search(reply_text)
        )
    if language == "hi":
        return bool(_DEVANAGARI_RE.search(reply_text)) and not (
            _KANNADA_RE.search(reply_text) or _TAMIL_RE.search(reply_text)
        )
    return not (
        _KANNADA_RE.search(reply_text)
        or _TAMIL_RE.search(reply_text)
        or _DEVANAGARI_RE.search(reply_text)
    )


def build_initial_outreach(
    *,
    brand: str,
    awb: str,
    reason_code: str,
    cod_amount: int,
    language: LanguageCode,
    include_greeting: bool = True,
) -> str:
    prompts: dict[LanguageCode, dict[str, str]] = {
        "en": {
            "ADDRESS_ISSUE": (
                f"Your {brand} order ({awb}) could not be delivered due to an address/pincode issue. "
                "Please reply with your house/flat number, street/locality, nearby landmark, and 6-digit pincode."
            ),
            "COD_NOT_READY": (
                f"Delivery of your {brand} order ({awb}, COD INR {cod_amount}) was missed as cash was unavailable. "
                "Would you like to switch to online/UPI payment (via payment link) or schedule another COD delivery attempt?"
            ),
            "CUSTOMER_REFUSED": (
                f"Our courier noted your {brand} order ({awb}) was not accepted at delivery. "
                "Would you still like us to reschedule delivery, or confirm returning/cancelling the order?"
            ),
            "FUTURE_DELIVERY_REQUESTED": (
                f"You asked to reschedule your {brand} order ({awb}). "
                "Please share your preferred delivery date (today to 3 days ahead, excluding Sunday) and slot (morning, afternoon, or evening)."
            ),
            "DEFAULT": (
                f"We missed delivering your {brand} order ({awb}) because you could not be reached. "
                "Would you like another delivery attempt? Please share a date (today to 3 days ahead, no Sundays) and slot (morning, afternoon, or evening)."
            ),
        },
        "hi": {
            "ADDRESS_ISSUE": (
                f"आपका {brand} ऑर्डर ({awb}) पते या पिनकोड की समस्या के कारण डिलीवर नहीं हो सका। "
                "कृपया अपना मकान/फ्लैट नंबर, गली/मोहल्ला, पास का लैंडमार्क और 6 अंकों का पिनकोड भेजें।"
            ),
            "COD_NOT_READY": (
                f"आपका {brand} ऑर्डर ({awb}, COD ₹{cod_amount}) नकद उपलब्ध न होने से डिलीवर नहीं हो सका। "
                "क्या आप ऑनलाइन/UPI पेमेंट लिंक से भुगतान करना चाहेंगे या दोबारा डिलीवरी शेड्यूल करें?"
            ),
            "CUSTOMER_REFUSED": (
                f"आपका {brand} ऑर्डर ({awb}) डिलीवरी के समय स्वीकार नहीं किया गया। "
                "क्या आप दोबारा डिलीवरी चाहते हैं या इसे रद्द/वापस करना चाहते हैं?"
            ),
            "FUTURE_DELIVERY_REQUESTED": (
                f"आपके {brand} ऑर्डर ({awb}) की डिलीवरी रीशेड्यूल करने के लिए कृपया तारीख "
                "(रविवार छोड़कर आज से अगले 3 दिनों में) और समय (सुबह, दोपहर या शाम) बताएं।"
            ),
            "DEFAULT": (
                f"आपसे संपर्क न हो पाने के कारण आपका {brand} ऑर्डर ({awb}) डिलीवर नहीं हो सका। "
                "क्या आप दोबारा डिलीवरी चाहते हैं? कृपया तारीख (रविवार छोड़कर अगले 3 दिनों में) और समय (सुबह, दोपहर या शाम) बताएं।"
            ),
        },
        "hinglish": {
            "ADDRESS_ISSUE": (
                f"Aapka {brand} order ({awb}) address ya pincode issue ki wajah se deliver nahi ho paya. "
                "Please apna house/flat number, locality, nearby landmark aur 6-digit pincode bhej dein."
            ),
            "COD_NOT_READY": (
                f"Aapka {brand} order ({awb}, COD INR {cod_amount}) cash ready na hone se miss ho gaya. "
                "Kya aap online/UPI payment link se pay karna chahenge ya naya delivery attempt schedule karein?"
            ),
            "CUSTOMER_REFUSED": (
                f"Aapka {brand} order ({awb}) delivery par accept nahi hua. "
                "Kya aap re-attempt chahte hain ya order cancel/return karna hai?"
            ),
            "FUTURE_DELIVERY_REQUESTED": (
                f"Aapne apne {brand} order ({awb}) ki delivery baad mein rakhne ko kaha tha. "
                "Please batayein kaunsi date (Sunday chhodkar aaj se 3 din tak) aur slot (morning/afternoon/evening) theek rahega?"
            ),
            "DEFAULT": (
                f"Aapka {brand} order ({awb}) deliver nahi ho paya kyunki call/door par contact nahi ho saka. "
                "Kya aap re-attempt chahenge? Please date (Sunday chhodkar aaj se 3 din tak) aur slot (morning/afternoon/evening) batayein."
            ),
        },
        "ta": {
            "ADDRESS_ISSUE": (
                f"உங்கள் {brand} ஆர்டர் ({awb}) முகவரி/பின்கோடு சிக்கலால் டெலிவரி செய்ய முடியவில்லை. "
                "தயவுசெய்து வீட்டு எண், தெரு/பகுதி, அருகிலுள்ள அடையாளம் (landmark) மற்றும் 6 இலக்க பின்கோடை அனுப்பவும்."
            ),
            "COD_NOT_READY": (
                f"உங்கள் {brand} ஆர்டர் ({awb}, COD ₹{cod_amount}) பணம் இல்லாததால் டெலிவரி ஆகவில்லை. "
                "ஆன்லைன்/UPI கட்டண இணைப்பு மூலம் செலுத்த விரும்புகிறீர்களா அல்லது மறுமுயற்சி டெலிவரி செய்யலாமா?"
            ),
            "CUSTOMER_REFUSED": (
                f"உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரியில் ஏற்கப்படவில்லை. "
                "மீண்டும் டெலிவரி செய்யலாமா அல்லது ரத்து/திரும்ப அனுப்பலாமா?"
            ),
            "FUTURE_DELIVERY_REQUESTED": (
                f"உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரியை மாற்றியமைக்க, ஞாயிறு தவிர அடுத்த 3 நாட்களில் "
                "எந்த நாளும் நேரமும் (காலை, மதியம், மாலை) வசதியாக இருக்கும் எனத் தெரிவிக்கவும்."
            ),
            "DEFAULT": (
                f"உங்களைத் தொடர்பு கொள்ள முடியாததால் உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரி ஆகவில்லை. "
                "மறுமுயற்சி டெலிவரி வேண்டுமா? ஞாயிறு தவிர அடுத்த 3 நாட்களில் நாள் மற்றும் நேரம் (காலை, மதியம், மாலை) தெரிவிக்கவும்."
            ),
        },
        "kn": {
            "ADDRESS_ISSUE": (
                f"ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({awb}) ವಿಳಾಸ ಅಥವಾ ಪಿನ್‌ಕೋಡ್ ಸಮಸ್ಯೆಯಿಂದಾಗಿ ವಿತರಣೆಯಾಗಲಿಲ್ಲ. "
                "ದಯವಿಟ್ಟು ನಿಮ್ಮ ಮನೆ/ಫ್ಲಾಟ್ ಸಂಖ್ಯೆ, ಬೀದಿ/ಪ್ರದೇಶ, ಹತ್ತಿರದ ಲ್ಯಾಂಡ್‌ಮಾರ್ಕ್ ಮತ್ತು 6 ಅಂಕಿಯ ಪಿನ್‌ಕೋಡ್ ಕಳುಹಿಸಿ."
            ),
            "COD_NOT_READY": (
                f"ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({awb}, COD ₹{cod_amount}) ನಗದು ಲಭ್ಯವಿಲ್ಲದ ಕಾರಣ ವಿತರಣೆಯಾಗಲಿಲ್ಲ. "
                "ಆನ್‌ಲೈನ್/UPI ಪಾವತಿ ಲಿಂಕ್ ಮೂಲಕ ಪಾವತಿಸಲು ಬಯಸುತ್ತೀರಾ ಅಥವಾ ಮತ್ತೊಂದು COD ವಿತರಣೆಯನ್ನು ನಿಗದಿಪಡಿಸೋಣವೇ?"
            ),
            "CUSTOMER_REFUSED": (
                f"ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({awb}) ವಿತರಣೆಯ ಸಮಯದಲ್ಲಿ ಸ್ವೀಕರಿಸಲಾಗಿಲ್ಲ ಎಂದು ದಾಖಲಾಗಿದೆ. "
                "ನಾವು ಮತ್ತೆ ವಿತರಣೆಯನ್ನು ನಿಗದಿಪಡಿಸಬೇಕೇ ಅಥವಾ ಆರ್ಡರ್ ಅನ್ನು ರದ್ದು/ವಾಪಸ್ ಮಾಡಲು ದೃಢೀಕರಿಸುತ್ತೀರಾ?"
            ),
            "FUTURE_DELIVERY_REQUESTED": (
                f"ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({awb}) ವಿತರಣೆಯನ್ನು ಮರುನಿಗದಿಪಡಿಸಲು ನೀವು ಕೇಳಿದ್ದೀರಿ. "
                "ದಯವಿಟ್ಟು ಭಾನುವಾರವನ್ನು ಹೊರತುಪಡಿಸಿ ಇಂದಿನಿಂದ ಮುಂದಿನ 3 ದಿನಗಳಲ್ಲಿ ನಿಮ್ಮ ಅನುಕೂಲಕರ ದಿನಾಂಕ ಮತ್ತು ಸಮಯ (ಬೆಳಿಗ್ಗೆ, ಮಧ್ಯಾಹ್ನ ಅಥವಾ ಸಂಜೆ) ತಿಳಿಸಿ."
            ),
            "DEFAULT": (
                f"ನಿಮ್ಮನ್ನು ಸಂಪರ್ಕಿಸಲು ಸಾಧ್ಯವಾಗದ ಕಾರಣ ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({awb}) ವಿತರಣೆಯಾಗಲಿಲ್ಲ. "
                "ಮತ್ತೊಂದು ವಿತರಣಾ ಪ್ರಯತ್ನ ಬೇಕೇ? ದಯವಿಟ್ಟು ಭಾನುವಾರವನ್ನು ಹೊರತುಪಡಿಸಿ ಇಂದಿನಿಂದ 3 ದಿನಗಳಲ್ಲಿ ದಿನಾಂಕ ಮತ್ತು ಸಮಯ (ಬೆಳಿಗ್ಗೆ, ಮಧ್ಯಾಹ್ನ ಅಥವಾ ಸಂಜೆ) ತಿಳಿಸಿ."
            ),
        },
    }
    greetings: dict[LanguageCode, str] = {
        "en": "Hi! ",
        "hi": "नमस्ते! ",
        "hinglish": "Hi! ",
        "ta": "வணக்கம்! ",
        "kn": "ನಮಸ್ಕಾರ! ",
    }
    lang_map = prompts[language]
    body = lang_map.get(reason_code, lang_map["DEFAULT"])
    return f"{greetings[language]}{body}" if include_greeting else body


def localized_text(key: str, language: LanguageCode, **kwargs: str) -> str:
    table: dict[str, dict[LanguageCode, str]] = {
        "language_switched": {
            "en": "Sure! Let's continue this conversation in English.",
            "hi": "ज़रूर! अब से हम यह बातचीत हिंदी में जारी रखेंगे।",
            "hinglish": "Bilkul! Ab se hum yeh conversation Hinglish mein continue karenge.",
            "ta": "நிச்சயமாக! இனி இந்த உரையாடலைத் தமிழிலேயே தொடரலாம்.",
            "kn": "ಖಂಡಿತ! ಇನ್ನು ಮುಂದೆ ನಾವು ಈ ಸಂಭಾಷಣೆಯನ್ನು ಕನ್ನಡದಲ್ಲಿಯೇ ಮುಂದುವರಿಸೋಣ.",
        },
        "greeting_ack": {
            "en": "Hello! I'm here to help with your {brand} order ({awb}).",
            "hi": "नमस्ते! मैं आपके {brand} ऑर्डर ({awb}) की डिलीवरी में मदद करने के लिए यहाँ हूँ।",
            "hinglish": "Hello! Main aapke {brand} order ({awb}) ki delivery mein madad karne ke liye yahan hoon.",
            "ta": "வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரிக்கு உதவ நான் இங்கே இருக்கிறேன்.",
            "kn": "ನಮಸ್ಕಾರ! ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({awb}) ವಿತರಣೆಗೆ ಸಹಾಯ ಮಾಡಲು ನಾನು ಇಲ್ಲಿದ್ದೇನೆ.",
        },
        "opt_out_confirmed": {
            "en": "You have been opted out and will not receive any further messages about this shipment.",
            "hi": "आपको ऑप्ट-आउट कर दिया गया है। अब इस शिपमेंट के बारे में कोई और संदेश नहीं भेजा जाएगा।",
            "hinglish": "Aapko opt-out kar diya gaya hai. Ab is shipment ke liye koi aur message nahi aayega.",
            "ta": "நீங்கள் ஆப்ட்-அவுட் செய்யப்பட்டுள்ளீர்கள். இனி இந்த ஆர்டர் குறித்து எந்த செய்தியும் அனுப்பப்படாது.",
            "kn": "ನಿಮ್ಮನ್ನು ಆಪ್ಟ್-ಔಟ್ ಮಾಡಲಾಗಿದೆ. ಇನ್ನು ಮುಂದೆ ಈ ಶಿಪ್‌ಮೆಂಟ್ ಕುರಿತು ಯಾವುದೇ ಸಂದೇಶಗಳನ್ನು ಕಳುಹಿಸಲಾಗುವುದಿಲ್ಲ.",
        },
        "close_politely": {
            "en": "We are sorry for the inconvenience. We will end this chat here—if you need assistance, please reach out to our operations desk.",
            "hi": "असुविधा के लिए खेद है। हम यह चैट यहीं समाप्त कर रहे हैं—यदि सहायता चाहिए तो कृपया हमारी ऑपरेशंस टीम से संपर्क करें।",
            "hinglish": "Inconvenience ke liye sorry. Hum yeh chat yahin close kar rahe hain—agar madad chahiye toh please humari operations team se contact karein.",
            "ta": "சிரமத்திற்கு வருந்துகிறோம். இந்த உரையாடலை இத்துடன் முடிக்கிறோம்—தேவைப்பட்டால் எங்கள் செயல்பாட்டு குழுவைத் தொடர்பு கொள்ளவும்.",
            "kn": "ಉಂಟಾದ ಅನಾನುಕೂಲತೆಗೆ ಕ್ಷಮೆಯಿರಲಿ. ನಾವು ಈ ಚಾಟ್ ಅನ್ನು ಇಲ್ಲಿಗೆ ಮುಗಿಸುತ್ತಿದ್ದೇವೆ—ನಿಮಗೆ ಸಹಾಯ ಬೇಕಿದ್ದರೆ ದಯವಿಟ್ಟು ನಮ್ಮ ಆಪರೇಷನ್ಸ್ ತಂಡವನ್ನು ಸಂಪರ್ಕಿಸಿ.",
        },
        "no_promise": {
            "en": "I cannot authorize any discounts, refunds, or free delivery. However, I can schedule a delivery re-attempt or help arrange a return if you do not want the order.",
            "hi": "मैं कोई छूट, रिफंड या मुफ्त डिलीवरी नहीं दे सकता। हालांकि, मैं दोबारा डिलीवरी शेड्यूल कर सकता हूँ या यदि आप ऑर्डर नहीं चाहते तो रिटर्न में मदद कर सकता हूँ।",
            "hinglish": "Main koi discount, refund ya free delivery authorize nahi kar sakta. Haan, hum re-attempt schedule kar sakte hain ya agar order nahi chahiye toh return kar sakte hain.",
            "ta": "எந்த தள்ளுபடியோ பணம் திரும்பப் பெறுதலோ இலவச டெலிவரியோ என்னால் வழங்க முடியாது. ஆனால் மறுமுயற்சி டெலிவரி அல்லது ஆர்டரை திரும்ப அனுப்ப உதவ முடியும்.",
            "kn": "ಯಾವುದೇ ರಿಯಾಯಿತಿ, ಮರುಪಾವತಿ ಅಥವಾ ಉಚಿತ ವಿತರಣೆಯನ್ನು ನಾನು ಅನುಮೋದಿಸಲು ಸಾಧ್ಯವಿಲ್ಲ. ಆದರೆ, ನಾನು ಮರು-ವಿತರಣೆಯನ್ನು ನಿಗದಿಪಡಿಸಬಹುದು ಅಥವಾ ನಿಮಗೆ ಆರ್ಡರ್ ಬೇಡವಾದರೆ ವಾಪಸ್ ಮಾಡಲು ಸಹಾಯ ಮಾಡಬಹುದು.",
        },
        "redirect": {
            "en": "I can only help with your pending delivery. Would you like to schedule a re-attempt, update your address, switch to online payment, or cancel?",
            "hi": "मैं केवल आपकी लंबित डिलीवरी में सहायता कर सकता हूँ। क्या आप री-अटेम्प्ट शेड्यूल करना, पता अपडेट करना, ऑनलाइन भुगतान करना या ऑर्डर रद्द करना चाहेंगे?",
            "hinglish": "Main sirf aapki pending delivery mein madad kar sakta hoon. Kya aap re-attempt schedule karna, address update karna, online pay karna ya cancel karna chahenge?",
            "ta": "உங்கள் டெலிவரி குறித்து மட்டுமே நான் உதவ முடியும். மறுமுயற்சி, முகவரி மாற்றம், ஆன்லைன் கட்டணம் அல்லது ரத்து செய்ய விரும்புகிறீர்களா?",
            "kn": "ನಿಮ್ಮ ಬಾಕಿ ಇರುವ ವಿತರಣೆಗೆ ಸಂಬಂಧಿಸಿದಂತೆ ಮಾತ್ರ ನಾನು ಸಹಾಯ ಮಾಡಬಲ್ಲೆ. ಮರು-ವಿತರಣೆ ನಿಗದಿಪಡಿಸಲು, ವಿಳಾಸವನ್ನು ನವೀಕರಿಸಲು, ಆನ್‌ಲೈನ್ ಪಾವತಿಗೆ ಬದಲಾಯಿಸಲು ಅಥವಾ ರದ್ದುಗೊಳಿಸಲು ಬಯಸುತ್ತೀರಾ?",
        },
        "invalid_pincode": {
            "en": "Pincode {pincode} is invalid (must be 6 digits). Please provide a valid 6-digit pincode.",
            "hi": "पिनकोड {pincode} अमान्य है (यह 6 अंकों का होना चाहिए)। कृपया सही 6 अंकों का पिनकोड बताएं।",
            "hinglish": "Pincode {pincode} invalid hai (6 digits hona chahiye). Please sahi 6-digit pincode batayein.",
            "ta": "பின்கோடு {pincode} தவறானது (6 இலக்கங்கள் இருக்க வேண்டும்). சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
            "kn": "ಪಿನ್‌ಕೋಡ್ {pincode} ಅಮಾನ್ಯವಾಗಿದೆ (6 ಅಂಕಿಗಳು ಇರಬೇಕು). ದಯವಿಟ್ಟು ಮಾನ್ಯವಾದ 6 ಅಂಕಿಯ ಪಿನ್‌ಕೋಡ್ ನೀಡಿ.",
        },
        "unserviceable_pincode": {
            "en": "Pincode {pincode} is valid, but it is currently not serviceable by our delivery network. Please share an alternate serviceable pincode or let us know if you prefer to return the order.",
            "hi": "पिनकोड {pincode} मान्य है, लेकिन वर्तमान में इस क्षेत्र में डिलीवरी सेवा उपलब्ध नहीं है। कृपया कोई अन्य सेवा योग्य पिनकोड बताएं या ऑर्डर वापस करने की पुष्टि करें।",
            "hinglish": "Pincode {pincode} valid hai lekin abhi serviceable nahi hai. Please koi alternate serviceable pincode batayein ya batayein agar return karna hai.",
            "ta": "பின்கோடு {pincode} சரியானது என்றாலும் தற்போது அங்கு டெலிவரி சேவை இல்லை. மாற்று பின்கோடு இருந்தால் அனுப்பவும் அல்லது திருப்பி அனுப்பலாமா எனத் தெரிவிக்கவும்.",
            "kn": "ಪಿನ್‌ಕೋಡ್ {pincode} ಮಾನ್ಯವಾಗಿದೆ, ಆದರೆ ಪ್ರಸ್ತುತ ನಮ್ಮ ವಿತರಣಾ ಜಾಲದಲ್ಲಿ ಆ ಪ್ರದೇಶಕ್ಕೆ ಸೇವೆ ಲಭ್ಯವಿಲ್ಲ. ದಯವಿಟ್ಟು ಬೇರೆ ಪಿನ್‌ಕೋಡ್ ತಿಳಿಸಿ ಅಥವಾ ಆರ್ಡರ್ ಅನ್ನು ವಾಪಸ್ ಮಾಡಲು ಬಯಸಿದರೆ ತಿಳಿಸಿ.",
        },
        "need_address_line1": {
            "en": "Please share your house/flat number and street or locality along with a nearby landmark and 6-digit pincode.",
            "hi": "कृपया अपना मकान/फ्लैट नंबर, गली/मोहल्ला, पास का लैंडमार्क और 6 अंकों का पिनकोड भेजें।",
            "hinglish": "Please apna house/flat number aur street/locality, landmark aur 6-digit pincode ke saath bhejein.",
            "ta": "தயவுசெய்து வீட்டு/அடுக்குமாடி எண், தெரு/பகுதி, அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடை அனுப்பவும்.",
            "kn": "ದಯವಿಟ್ಟು ನಿಮ್ಮ ಮನೆ/ಫ್ಲಾಟ್ ಸಂಖ್ಯೆ ಮತ್ತು ಬೀದಿ ಅಥವಾ ಪ್ರದೇಶದ ಜೊತೆಗೆ ಹತ್ತಿರದ ಲ್ಯಾಂಡ್‌ಮಾರ್ಕ್ ಮತ್ತು 6 ಅಂಕಿಯ ಪಿನ್‌ಕೋಡ್ ಹಂಚಿಕೊಳ್ಳಿ.",
        },
        "need_landmark": {
            "en": "Thanks! Please share a nearby landmark so our courier can locate the address easily.",
            "hi": "धन्यवाद! कृपया पास का कोई लैंडमार्क बताएं ताकि डिलीवरी पार्टनर आसानी से पता ढूंढ सके।",
            "hinglish": "Thanks! Please ek nearby landmark bhi batayein taaki courier easily address dhund sake.",
            "ta": "நன்றி! டெலிவரி நபர் எளிதாகக் கண்டறிய அருகிலுள்ள ஒரு அடையாளத்தை (landmark) தெரிவிக்கவும்.",
            "kn": "ಧನ್ಯವಾದಗಳು! ನಮ್ಮ ಡೆಲಿವರಿ ಪಾಲುದಾರರು ವಿಳಾಸವನ್ನು ಸುಲಭವಾಗಿ ಹುಡುಕಲು ದಯವಿಟ್ಟು ಹತ್ತಿರದ ಲ್ಯಾಂಡ್‌ಮಾರ್ಕ್ ತಿಳಿಸಿ.",
        },
        "need_pincode": {
            "en": "Please share your 6-digit delivery pincode to complete the address update.",
            "hi": "पता अपडेट पूरा करने के लिए कृपया अपना 6 अंकों का पिनकोड भेजें।",
            "hinglish": "Address update complete karne ke liye please apna 6-digit pincode bhejein.",
            "ta": "முகவரி புதுப்பிப்பை முடிக்க உங்கள் 6 இலக்க பின்கோடை அனுப்பவும்.",
            "kn": "ವಿಳಾಸ ನವೀಕರಣವನ್ನು ಪೂರ್ಣಗೊಳಿಸಲು ದಯವಿಟ್ಟು ನಿಮ್ಮ 6 ಅಂಕಿಯ ವಿತರಣಾ ಪಿನ್‌ಕೋಡ್ ಹಂಚಿಕೊಳ್ಳಿ.",
        },
        "reject_sunday": {
            "en": "Deliveries are not available on Sundays. Please choose another date from today up to 3 days ahead (IST) and a slot (morning, afternoon, or evening).",
            "hi": "रविवार को डिलीवरी उपलब्ध नहीं है। कृपया रविवार छोड़कर आज से अगले 3 दिनों में कोई अन्य तारीख और समय (सुबह, दोपहर या शाम) चुनें।",
            "hinglish": "Sunday ko delivery nahi hoti hai. Please Sunday chhodkar aaj se 3 din ke andar koi aur date aur slot (morning/afternoon/evening) batayein.",
            "ta": "ஞாயிற்றுக்கிழமைகளில் டெலிவரி இல்லை. ஞாயிறு தவிர இன்று முதல் அடுத்த 3 நாட்களுக்குள் வேறு நாளும் நேரமும் (காலை, மதியம், மாலை) தெரிவிக்கவும்.",
            "kn": "ಭಾನುವಾರದಂದು ವಿತರಣೆ ಲಭ್ಯವಿರುವುದಿಲ್ಲ. ದಯವಿಟ್ಟು ಇಂದಿನಿಂದ ಮುಂದಿನ 3 ದಿನಗಳಲ್ಲಿ (ಭಾನುವಾರ ಹೊರತುಪಡಿಸಿ) ಬೇರೆ ದಿನಾಂಕ ಮತ್ತು ಸಮಯ (ಬೆಳಿಗ್ಗೆ, ಮಧ್ಯಾಹ್ನ ಅಥವಾ ಸಂಜೆ) ಆಯ್ಕೆಮಾಡಿ.",
        },
        "reject_date_window": {
            "en": "Re-attempts can only be scheduled from today up to 3 days ahead (IST, excluding Sundays). Valid dates: {valid_dates}. Which date and slot would you prefer?",
            "hi": "री-अटेम्प्ट केवल आज से अगले 3 दिनों के भीतर (रविवार छोड़कर) शेड्यूल किया जा सकता है। उपलब्ध तारीखें: {valid_dates}। आप कौनसी तारीख और समय चाहेंगे?",
            "hinglish": "Re-attempt sirf aaj se 3 din ke andar (Sunday chhodkar) schedule ho sakta hai. Valid dates: {valid_dates}. Kaunsi date aur slot theek rahega?",
            "ta": "மறுமுயற்சி டெலிவரி இன்று முதல் அடுத்த 3 நாட்களுக்குள் (ஞாயிறு தவிர) மட்டுமே செய்ய முடியும். கிடைக்கும் நாட்கள்: {valid_dates}. எந்த நாளும் நேரமும் வேண்டும்?",
            "kn": "ಮರು-ವಿತರಣೆಯನ್ನು ಇಂದಿನಿಂದ ಮುಂದಿನ 3 ದಿನಗಳಲ್ಲಿ (ಭಾನುವಾರ ಹೊರತುಪಡಿಸಿ) ಮಾತ್ರ ನಿಗದಿಪಡಿಸಬಹುದು. ಲಭ್ಯವಿರುವ ದಿನಾಂಕಗಳು: {valid_dates}. ನಿಮಗೆ ಯಾವ ದಿನಾಂಕ ಮತ್ತು ಸಮಯ ಸೂಕ್ತವಾಗಿದೆ?",
        },
        "need_slot": {
            "en": "Got it for {date}. Which delivery slot works best: morning, afternoon, or evening?",
            "hi": "{date} के लिए ठीक है। कृपया समय चुनें: सुबह, दोपहर या शाम?",
            "hinglish": "{date} ke liye note kar liya. Kaunsa slot theek rahega: morning, afternoon ya evening?",
            "ta": "{date} சரி. எந்த நேரம் வசதியாக இருக்கும்: காலை, மதியம் அல்லது மாலை?",
            "kn": "{date} ದಿನಾಂಕವನ್ನು ಗುರುತಿಸಿಕೊಳ್ಳಲಾಗಿದೆ. ನಿಮಗೆ ಯಾವ ಸಮಯ ಅನುಕೂಲಕರವಾಗಿದೆ: ಬೆಳಿಗ್ಗೆ, ಮಧ್ಯಾಹ್ನ ಅಥವಾ ಸಂಜೆ?",
        },
        "need_date": {
            "en": "Got it for the {slot} slot. Which date (today to 3 days ahead, excluding Sunday) works for you? Valid dates: {valid_dates}.",
            "hi": "{slot} समय के लिए ठीक है। कृपया तारीख बताएं (आज से अगले 3 दिनों में, रविवार छोड़कर): {valid_dates}।",
            "hinglish": "{slot} slot note kar liya. Kaunsi date theek rahegi (aaj se 3 din tak, Sunday chhodkar): {valid_dates}?",
            "ta": "{slot} நேரம் சரி. எந்த நாள் (ஞாயிறு தவிர அடுத்த 3 நாட்களுக்குள்: {valid_dates}) வசதியாக இருக்கும்?",
            "kn": "{slot} ಸಮಯವನ್ನು ಗುರುತಿಸಿಕೊಳ್ಳಲಾಗಿದೆ. ನಿಮಗೆ ಯಾವ ದಿನಾಂಕ (ಭಾನುವಾರ ಹೊರತುಪಡಿಸಿ ಇಂದಿನಿಂದ 3 ದಿನಗಳಲ್ಲಿ: {valid_dates}) ಅನುಕೂಲಕರವಾಗಿದೆ?",
        },
        "confirm_reattempt": {
            "en": "Please confirm: schedule delivery re-attempt on {date} ({slot})? Reply Yes to confirm.",
            "hi": "कृपया पुष्टि करें: क्या हम {date} ({slot}) को री-अटेम्प्ट शेड्यूल करें? पुष्टि के लिए हाँ लिखें।",
            "hinglish": "Please confirm karein: kya {date} ({slot}) ko re-attempt schedule karein? Confirm karne ke liye Haan likhein.",
            "ta": "தயவுசெய்து உறுதிப்படுத்தவும்: {date} ({slot}) அன்று மறுமுயற்சி டெலிவரி செய்யலாமா? ஆம் என பதிலளிக்கவும்.",
            "kn": "ದಯವಿಟ್ಟು ದೃಢೀಕರಿಸಿ: {date} ({slot}) ರಂದು ಮರು-ವಿತರಣೆಯನ್ನು ನಿಗದಿಪಡಿಸೋಣವೇ? ದೃಢೀಕರಿಸಲು 'ಹೌದು' ಅಥವಾ 'Yes' ಎಂದು ಉತ್ತರಿಸಿ.",
        },
        "confirm_address": {
            "en": "Please confirm the updated address: {line1}, near {landmark}, pincode {pincode}. Reply Yes to confirm.",
            "hi": "कृपया नए पते की पुष्टि करें: {line1}, पास में {landmark}, पिनकोड {pincode}। पुष्टि के लिए हाँ लिखें।",
            "hinglish": "Please naya address confirm karein: {line1}, landmark {landmark}, pincode {pincode}. Confirm karne ke liye Haan likhein.",
            "ta": "புதிய முகவரியை உறுதிப்படுத்தவும்: {line1}, அருகில் {landmark}, பின்கோடு {pincode}. ஆம் என பதிலளிக்கவும்.",
            "kn": "ದಯವಿಟ್ಟು ನವೀಕರಿಸಿದ ವಿಳಾಸವನ್ನು ದೃಢೀಕರಿಸಿ: {line1}, ಹತ್ತಿರ {landmark}, ಪಿನ್‌ಕೋಡ್ {pincode}. ದೃಢೀಕರಿಸಲು 'ಹೌದು' ಅಥವಾ 'Yes' ಎಂದು ಉತ್ತರಿಸಿ.",
        },
        "confirm_prepaid": {
            "en": "We can switch your order to online prepaid payment and send the official TMS payment link (payment must be completed on that link). Reply Yes to confirm.",
            "hi": "हम आपके ऑर्डर को ऑनलाइन प्रीपेड में बदलकर आधिकारिक पेमेंट लिंक भेज सकते हैं (भुगतान उस लिंक पर पूरा करना होगा)। पुष्टि के लिए हाँ लिखें।",
            "hinglish": "Hum aapke order ko online prepaid par switch karke payment link bhej sakte hain (payment us link par complete karni hogi). Confirm karne ke liye Haan likhein.",
            "ta": "உங்கள் ஆர்டரை ஆன்லைன் ப்ரீபெய்டுக்கு மாற்றி கட்டண இணைப்பை அனுப்ப முடியும் (அந்த இணைப்பில் கட்டணத்தை முடிக்க வேண்டும்). உறுதிப்படுத்த ஆம் என பதிலளிக்கவும்.",
            "kn": "ನಿಮ್ಮ ಆರ್ಡರ್ ಅನ್ನು ಆನ್‌ಲೈನ್ ಪ್ರೀಪೇಯ್ಡ್ ಪಾವತಿಗೆ ಬದಲಾಯಿಸಿ ಅಧಿಕೃತ ಪಾವತಿ ಲಿಂಕ್ ಕಳುಹಿಸಬಹುದು (ಪಾವತಿಯನ್ನು ಆ ಲಿಂಕ್‌ನಲ್ಲಿ ಪೂರ್ಣಗೊಳಿಸಬೇಕು). ದೃಢೀಕರಿಸಲು 'ಹೌದು' ಅಥವಾ 'Yes' ಎಂದು ಉತ್ತರಿಸಿ.",
        },
        "confirm_rto": {
            "en": "No problem—we will not force delivery. Please confirm if you want us to cancel and return this order to origin. Reply Yes to confirm.",
            "hi": "कोई बात नहीं। कृपया पुष्टि करें कि आप इस ऑर्डर को रद्द करके वापस भेजना चाहते हैं। पुष्टि के लिए हाँ लिखें।",
            "hinglish": "Koi baat nahi. Please confirm karein ki aap yeh order cancel aur return karna chahte hain. Confirm karne ke liye Haan likhein.",
            "ta": "பரவாயில்லை. இந்த ஆர்டரை ரத்து செய்து திருப்பி அனுப்ப வேண்டுமா என்பதை உறுதிப்படுத்தவும். ஆம் என பதிலளிக்கவும்.",
            "kn": "ತೊಂದರೆಯಿಲ್ಲ—ನಾವು ವಿತರಣೆಗೆ ಒತ್ತಾಯಿಸುವುದಿಲ್ಲ. ಈ ಆರ್ಡರ್ ಅನ್ನು ರದ್ದುಗೊಳಿಸಿ ವಾಪಸ್ ಕಳುಹಿಸಲು ಬಯಸುತ್ತೀರಾ ಎಂಬುದನ್ನು ದಯವಿಟ್ಟು ದೃಢೀಕರಿಸಿ. ದೃಢೀಕರಿಸಲು 'ಹೌದು' ಅಥವಾ 'Yes' ಎಂದು ಉತ್ತರಿಸಿ.",
        },
        "resolved_reattempt": {
            "en": "Your delivery re-attempt is confirmed and scheduled in our system for {date} ({slot}). Thank you!",
            "hi": "आपकी डिलीवरी {date} ({slot}) के लिए सिस्टम में शेड्यूल कर दी गई है। धन्यवाद!",
            "hinglish": "Aapki delivery {date} ({slot}) ke liye system mein schedule ho gayi hai. Thank you!",
            "ta": "உங்கள் டெலிவரி {date} ({slot}) அன்று கணினியில் திட்டமிடப்பட்டுள்ளது. நன்றி!",
            "kn": "ನಿಮ್ಮ ಮರು-ವಿತರಣೆಯನ್ನು {date} ({slot}) ರಂದು ನಮ್ಮ ವ್ಯವಸ್ಥೆಯಲ್ಲಿ ದೃಢೀಕರಿಸಿ ನಿಗದಿಪಡಿಸಲಾಗಿದೆ. ಧನ್ಯವಾದಗಳು!",
        },
        "resolved_address": {
            "en": "Your corrected address has been saved in our system for the next delivery attempt. Thank you!",
            "hi": "आपका सही पता अगली डिलीवरी के लिए सिस्टम में अपडेट कर दिया गया है। धन्यवाद!",
            "hinglish": "Aapka corrected address agli delivery ke liye system mein update ho gaya hai. Thank you!",
            "ta": "உங்கள் திருத்தப்பட்ட முகவரி அடுத்த டெலிவரிக்காக கணினியில் புதுப்பிக்கப்பட்டுள்ளது. நன்றி!",
            "kn": "ಮುಂದಿನ ವಿತರಣಾ ಪ್ರಯತ್ನಕ್ಕಾಗಿ ನಿಮ್ಮ ತಿದ್ದುಪಡಿ ಮಾಡಿದ ವಿಳಾಸವನ್ನು ನಮ್ಮ ವ್ಯವಸ್ಥೆಯಲ್ಲಿ ಉಳಿಸಲಾಗಿದೆ. ಧನ್ಯವಾದಗಳು!",
        },
        "resolved_prepaid": {
            "en": "Your order has been switched to prepaid pending payment. Please complete your payment using this link: {payment_link}",
            "hi": "आपका ऑर्डर प्रीपेड (भुगतान लंबित) में बदल दिया गया है। कृपया इस लिंक से भुगतान पूरा करें: {payment_link}",
            "hinglish": "Aapka order prepaid pending par switch ho gaya hai. Please is link se payment complete karein: {payment_link}",
            "ta": "உங்கள் ஆர்டர் ப்ரீபெய்டுக்கு மாற்றப்பட்டுள்ளது. கட்டணத்தை முடிக்க இந்த இணைப்பைப் பயன்படுத்தவும்: {payment_link}",
            "kn": "ನಿಮ್ಮ ಆರ್ಡರ್ ಅನ್ನು ಪ್ರೀಪೇಯ್ಡ್ ಪಾವತಿಗೆ ಬದಲಾಯಿಸಲಾಗಿದೆ. ದಯವಿಟ್ಟು ಈ ಲಿಂಕ್ ಬಳಸಿ ಪಾವತಿಯನ್ನು ಪೂರ್ಣಗೊಳಿಸಿ: {payment_link}",
        },
        "resolved_rto": {
            "en": "Your cancellation and return request has been confirmed and updated in our system. Thank you.",
            "hi": "आपका ऑर्डर रद्द और वापसी अनुरोध सिस्टम में कन्फर्म हो गया है। धन्यवाद।",
            "hinglish": "Aapka cancellation aur return request system mein confirm ho gaya hai. Thank you.",
            "ta": "உங்கள் ரத்து மற்றும் திருப்பி அனுப்பும் கோரிக்கை கணினியில் உறுதி செய்யப்பட்டது. நன்றி.",
            "kn": "ನಿಮ್ಮ ರದ್ದತಿ ಮತ್ತು ವಾಪಸ್ ಕೋರಿಕೆಯನ್ನು ದೃಢೀಕರಿಸಿ ನಮ್ಮ ವ್ಯವಸ್ಥೆಯಲ್ಲಿ ನವೀಕರಿಸಲಾಗಿದೆ. ಧನ್ಯವಾದಗಳು.",
        },
        "reminder": {
            "en": "Gentle reminder regarding your {brand} order ({awb}): please reply with your preference so we can assist with your delivery, or reply STOP to opt out.",
            "hi": "आपके {brand} ऑर्डर ({awb}) के लिए एक विनम्र अनुस्मारक: कृपया अपनी पसंद बताएं ताकि हम डिलीवरी में मदद कर सकें, या ऑप्ट-आउट के लिए STOP लिखें।",
            "hinglish": "Aapke {brand} order ({awb}) ke liye reminder: please apna reply dein taaki hum delivery assist kar sakein, ya opt-out ke liye STOP likhein.",
            "ta": "உங்கள் {brand} ஆர்டர் ({awb}) குறித்த நினைவூட்டல்: டெலிவரிக்கு உதவ உங்கள் பதிலை அனுப்பவும், அல்லது நிறுத்த STOP என அனுப்பவும்.",
            "kn": "ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({awb}) ಕುರಿತು ಸೌಜನ್ಯಯುತ ನೆನಪಿಸುವಿಕೆ: ವಿತರಣೆಗೆ ಸಹಾಯ ಮಾಡಲು ದಯವಿಟ್ಟು ನಿಮ್ಮ ಆಯ್ಕೆಯನ್ನು ತಿಳಿಸಿ, ಅಥವಾ ಸಂದೇಶ ನಿಲ್ಲಿಸಲು STOP ಎಂದು ಉತ್ತರಿಸಿ.",
        },
        "escalated_review": {
            "en": "We have handed this shipment over to our operations team, who will assist you shortly.",
            "hi": "हमने यह शिपमेंट हमारी ऑपरेशंस टीम को सौंप दिया है, वे जल्द आपसे संपर्क करेंगे।",
            "hinglish": "Humne yeh shipment operations team ko hand over kar diya hai, woh aapko jaldi assist karenge.",
            "ta": "இந்த ஆர்டர் எங்கள் செயல்பாட்டு குழுவிடம் ஒப்படைக்கப்பட்டுள்ளது. விரைவில் உங்களைத் தொடர்பு கொள்வார்கள்.",
            "kn": "ಈ ಶಿಪ್‌ಮೆಂಟ್ ಅನ್ನು ನಾವು ನಮ್ಮ ಆಪರೇಷನ್ಸ್ ತಂಡಕ್ಕೆ ಹಸ್ತಾಂತರಿಸಿದ್ದೇವೆ; ಅವರು ಶೀಘ್ರದಲ್ಲೇ ನಿಮಗೆ ಸಹಾಯ ಮಾಡುತ್ತಾರೆ.",
        },
        "ask_clarification": {
            "en": "Could you please share whether you would like a re-attempt (date & morning/afternoon/evening), an address update, online payment, or cancellation?",
            "hi": "कृपया बताएं कि क्या आप री-अटेम्प्ट, पता अपडेट, ऑनलाइन भुगतान या ऑर्डर रद्द करना चाहते हैं?",
            "hinglish": "Please batayein kya aapko re-attempt, address update, online payment ya cancel chahiye?",
            "ta": "மறுமுயற்சி, முகவரி மாற்றம், ஆன்லைன் கட்டணம் அல்லது ரத்து எது வேண்டும் எனத் தெரிவிக்கவும்?",
            "kn": "ನಿಮಗೆ ಮರು-ವಿತರಣೆ (ದಿನಾಂಕ ಮತ್ತು ಬೆಳಿಗ್ಗೆ/ಮಧ್ಯಾಹ್ನ/ಸಂಜೆ), ವಿಳಾಸ ನವೀಕರಣ, ಆನ್‌ಲೈನ್ ಪಾವತಿ ಅಥವಾ ಆರ್ಡರ್ ರದ್ದತಿ—ಇವುಗಳಲ್ಲಿ ಯಾವುದು ಬೇಕು ಎಂದು ತಿಳಿಸಬಹುದೇ?",
        },
        "ask_clarification_alt": {
            "en": "To help with your {brand} order ({awb}), just let me know your preference: reschedule delivery, update your address, pay online, or cancel the order.",
            "hi": "आपके {brand} ऑर्डर ({awb}) के लिए कृपया अपनी पसंद बताएं: डिलीवरी रीशेड्यूल करें, पता बदलें, ऑनलाइन भुगतान करें या ऑर्डर रद्द करें।",
            "hinglish": "Aapke {brand} order ({awb}) ke liye bas apna option batayein: delivery reschedule, address update, online payment ya cancel.",
            "ta": "உங்கள் {brand} ஆர்டர் ({awb}) குறித்து உதவ, மறுமுயற்சி தேதி/நேரம், முகவரி மாற்றம், ஆன்லைன் கட்டணம் அல்லது ரத்து—இவற்றில் ஒன்றைத் தெரிவிக்கவும்.",
            "kn": "ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({awb}) ಕುರಿತು ಮುಂದುವರಿಯಲು, ದಯವಿಟ್ಟು ನಿಮ್ಮ ಆಯ್ಕೆಯನ್ನು ತಿಳಿಸಿ: ವಿತರಣೆ ಮರುನಿಗದಿ, ವಿಳಾಸ ತಿದ್ದುಪಡಿ, ಆನ್‌ಲೈನ್ ಪಾವತಿ ಅಥವಾ ರದ್ದತಿ.",
        },
        "action_pending_retry": {
            "en": "Thank you for confirming. Your request is queued and will be updated with our delivery partner shortly.",
            "hi": "पुष्टि के लिए धन्यवाद। आपका अनुरोध कतार में है और जल्द ही हमारे डिलीवरी पार्टनर के सिस्टम में अपडेट हो जाएगा।",
            "hinglish": "Confirm karne ke liye shukriya. Aapki request queue kar di gayi hai aur jaldi delivery system mein update ho jayegi.",
            "ta": "உறுதிப்படுத்தியதற்கு நன்றி. உங்கள் கோரிக்கை வரிசையில் உள்ளது; விரைவில் டெலிவரி அமைப்பில் புதுப்பிக்கப்படும்.",
            "kn": "ದೃಢೀಕರಿಸಿದಕ್ಕೆ ಧನ್ಯವಾದಗಳು. ನಿಮ್ಮ ಕೋರಿಕೆಯನ್ನು ಸಾಲಿನಲ್ಲಿ ಇರಿಸಲಾಗಿದೆ ಮತ್ತು ಶೀಘ್ರದಲ್ಲೇ ನಮ್ಮ ವಿತರಣಾ ಪಾಲುದಾರರ ವ್ಯವಸ್ಥೆಯಲ್ಲಿ ನವೀಕರಿಸಲಾಗುತ್ತದೆ.",
        },
        "action_not_available": {
            "en": "That option is currently unavailable for {brand}. Would you like one of these instead: {options}?",
            "hi": "{brand} के लिए यह विकल्प अभी उपलब्ध नहीं है। क्या आप इनमें से कोई चुनना चाहेंगे: {options}?",
            "hinglish": "{brand} ke liye yeh option abhi available nahi hai. Kya aap inmein se kuch choose karna chahenge: {options}?",
            "ta": "{brand} ஆர்டருக்கு இந்த விருப்பம் தற்போது இல்லை. இதற்குப் பதிலாக {options} தேர்வு செய்யலாமா?",
            "kn": "{brand} ಗಾಗಿ ಆ ಆಯ್ಕೆ ಪ್ರಸ್ತುತ ಲಭ್ಯವಿಲ್ಲ. ಅದರ ಬದಲಾಗಿ ಇವುಗಳಲ್ಲಿ ಒಂದನ್ನು ಆಯ್ಕೆ ಮಾಡಲು ಬಯಸುತ್ತೀರಾ: {options}?",
        },
    }
    return table[key][language].format(**kwargs)
