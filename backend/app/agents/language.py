import re
from typing import Literal

LanguageCode = Literal["en", "hi", "hinglish", "ta"]

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")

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


def detect_language(text: str, fallback: str | None = "en") -> LanguageCode:
    """Detect script/language among en, hi, hinglish, and ta (including Roman Tamil)."""
    if _TAMIL_RE.search(text):
        return "ta"
    if _DEVANAGARI_RE.search(text):
        return "hi"
    tokens = set(re.findall(r"[a-zA-Z]+", text.lower()))
    if tokens & _ROMAN_TAMIL_MARKERS:
        return "ta"
    if tokens & _HINGLISH_MARKERS:
        return "hinglish"
    if fallback in {"en", "hi", "hinglish", "ta"}:
        return fallback  # type: ignore[return-value]
    return "en"


def normalize_initial_language(preferred_language: str | None) -> LanguageCode:
    if preferred_language in {"en", "hi", "hinglish", "ta"}:
        return preferred_language  # type: ignore[return-value]
    return "en"


def build_initial_outreach(
    *,
    brand: str,
    awb: str,
    reason_code: str,
    cod_amount: int,
    language: LanguageCode,
) -> str:
    prompts: dict[LanguageCode, dict[str, str]] = {
        "en": {
            "ADDRESS_ISSUE": (
                f"Hi! Your {brand} order ({awb}) could not be delivered due to an address/pincode issue. "
                "Please reply with your house/flat number, street/locality, nearby landmark, and 6-digit pincode."
            ),
            "COD_NOT_READY": (
                f"Hi! Delivery of your {brand} order ({awb}, COD INR {cod_amount}) was missed as cash was unavailable. "
                "Would you like to switch to online/UPI payment (via payment link) or schedule another COD delivery attempt?"
            ),
            "CUSTOMER_REFUSED": (
                f"Hi! Our courier noted your {brand} order ({awb}) was not accepted at delivery. "
                "Would you still like us to reschedule delivery, or confirm returning/cancelling the order?"
            ),
            "FUTURE_DELIVERY_REQUESTED": (
                f"Hi! You asked to reschedule your {brand} order ({awb}). "
                "Please share your preferred delivery date (today to 3 days ahead, excluding Sunday) and slot (morning, afternoon, or evening)."
            ),
            "DEFAULT": (
                f"Hi! We missed delivering your {brand} order ({awb}) because you could not be reached. "
                "Would you like another delivery attempt? Please share a date (today to 3 days ahead, no Sundays) and slot (morning, afternoon, or evening)."
            ),
        },
        "hi": {
            "ADDRESS_ISSUE": (
                f"नमस्ते! आपका {brand} ऑर्डर ({awb}) पते या पिनकोड की समस्या के कारण डिलीवर नहीं हो सका। "
                "कृपया अपना मकान/फ्लैट नंबर, गली/मोहल्ला, पास का लैंडमार्क और 6 अंकों का पिनकोड भेजें।"
            ),
            "COD_NOT_READY": (
                f"नमस्ते! आपका {brand} ऑर्डर ({awb}, COD ₹{cod_amount}) नकद उपलब्ध न होने से डिलीवर नहीं हो सका। "
                "क्या आप ऑनलाइन/UPI पेमेंट लिंक से भुगतान करना चाहेंगे या दोबारा डिलीवरी शेड्यूल करें?"
            ),
            "CUSTOMER_REFUSED": (
                f"नमस्ते! आपका {brand} ऑर्डर ({awb}) डिलीवरी के समय स्वीकार नहीं किया गया। "
                "क्या आप दोबारा डिलीवरी चाहते हैं या इसे रद्द/वापस करना चाहते हैं?"
            ),
            "FUTURE_DELIVERY_REQUESTED": (
                f"नमस्ते! आपके {brand} ऑर्डर ({awb}) की डिलीवरी रीशेड्यूल करने के लिए कृपया तारीख "
                "(रविवार छोड़कर आज से अगले 3 दिनों में) और समय (सुबह, दोपहर या शाम) बताएं।"
            ),
            "DEFAULT": (
                f"नमस्ते! आपसे संपर्क न हो पाने के कारण आपका {brand} ऑर्डर ({awb}) डिलीवर नहीं हो सका। "
                "क्या आप दोबारा डिलीवरी चाहते हैं? कृपया तारीख (रविवार छोड़कर अगले 3 दिनों में) और समय (सुबह, दोपहर या शाम) बताएं।"
            ),
        },
        "hinglish": {
            "ADDRESS_ISSUE": (
                f"Hi! Aapka {brand} order ({awb}) address ya pincode issue ki wajah se deliver nahi ho paya. "
                "Please apna house/flat number, locality, nearby landmark aur 6-digit pincode bhej dein."
            ),
            "COD_NOT_READY": (
                f"Hi! Aapka {brand} order ({awb}, COD INR {cod_amount}) cash ready na hone se miss ho gaya. "
                "Kya aap online/UPI payment link se pay karna chahenge ya naya delivery attempt schedule karein?"
            ),
            "CUSTOMER_REFUSED": (
                f"Hi! Aapka {brand} order ({awb}) delivery par accept nahi hua. "
                "Kya aap re-attempt chahte hain ya order cancel/return karna hai?"
            ),
            "FUTURE_DELIVERY_REQUESTED": (
                f"Hi! Aapne apne {brand} order ({awb}) ki delivery baad mein rakhne ko kaha tha. "
                "Please batayein kaunsi date (Sunday chhodkar aaj se 3 din tak) aur slot (morning/afternoon/evening) theek rahega?"
            ),
            "DEFAULT": (
                f"Hi! Aapka {brand} order ({awb}) deliver nahi ho paya kyunki call/door par contact nahi ho saka. "
                "Kya aap re-attempt chahenge? Please date (Sunday chhodkar aaj se 3 din tak) aur slot (morning/afternoon/evening) batayein."
            ),
        },
        "ta": {
            "ADDRESS_ISSUE": (
                f"வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}) முகவரி/பின்கோடு சிக்கலால் டெலிவரி செய்ய முடியவில்லை. "
                "தயவுசெய்து வீட்டு எண், தெரு/பகுதி, அருகிலுள்ள அடையாளம் (landmark) மற்றும் 6 இலக்க பின்கோடை அனுப்பவும்."
            ),
            "COD_NOT_READY": (
                f"வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}, COD ₹{cod_amount}) பணம் இல்லாததால் டெலிவரி ஆகவில்லை. "
                "ஆன்லைன்/UPI கட்டண இணைப்பு மூலம் செலுத்த விரும்புகிறீர்களா அல்லது மறுமுயற்சி டெலிவரி செய்யலாமா?"
            ),
            "CUSTOMER_REFUSED": (
                f"வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரியில் ஏற்கப்படவில்லை. "
                "மீண்டும் டெலிவரி செய்யலாமா அல்லது ரத்து/திரும்ப அனுப்பலாமா?"
            ),
            "FUTURE_DELIVERY_REQUESTED": (
                f"வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரியை மாற்றியமைக்க, ஞாயிறு தவிர அடுத்த 3 நாட்களில் "
                "எந்த நாளும் நேரமும் (காலை, மதியம், மாலை) வசதியாக இருக்கும் எனத் தெரிவிக்கவும்."
            ),
            "DEFAULT": (
                f"வணக்கம்! உங்களைத் தொடர்பு கொள்ள முடியாததால் உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரி ஆகவில்லை. "
                "மறுமுயற்சி டெலிவரி வேண்டுமா? ஞாயிறு தவிர அடுத்த 3 நாட்களில் நாள் மற்றும் நேரம் (காலை, மதியம், மாலை) தெரிவிக்கவும்."
            ),
        },
    }
    lang_map = prompts[language]
    return lang_map.get(reason_code, lang_map["DEFAULT"])


def localized_text(key: str, language: LanguageCode, **kwargs: str) -> str:
    table: dict[str, dict[LanguageCode, str]] = {
        "opt_out_confirmed": {
            "en": "You have been opted out and will not receive any further messages about this shipment.",
            "hi": "आपको ऑप्ट-आउट कर दिया गया है। अब इस शिपमेंट के बारे में कोई और संदेश नहीं भेजा जाएगा।",
            "hinglish": "Aapko opt-out kar diya gaya hai. Ab is shipment ke liye koi aur message nahi aayega.",
            "ta": "நீங்கள் ஆப்ட்-அவுட் செய்யப்பட்டுள்ளீர்கள். இனி இந்த ஆர்டர் குறித்து எந்த செய்தியும் அனுப்பப்படாது.",
        },
        "close_politely": {
            "en": "We are sorry for the inconvenience. We will end this chat here—if you need assistance, please reach out to our operations desk.",
            "hi": "असुविधा के लिए खेद है। हम यह चैट यहीं समाप्त कर रहे हैं—यदि सहायता चाहिए तो कृपया हमारी ऑपरेशंस टीम से संपर्क करें।",
            "hinglish": "Inconvenience ke liye sorry. Hum yeh chat yahin close kar rahe hain—agar madad chahiye toh please humari operations team se contact karein.",
            "ta": "சிரமத்திற்கு வருந்துகிறோம். இந்த உரையாடலை இத்துடன் முடிக்கிறோம்—தேவைப்பட்டால் எங்கள் செயல்பாட்டு குழுவைத் தொடர்பு கொள்ளவும்.",
        },
        "no_promise": {
            "en": "I cannot authorize any discounts, refunds, or free delivery. However, I can schedule a delivery re-attempt or help arrange a return if you do not want the order.",
            "hi": "मैं कोई छूट, रिफंड या मुफ्त डिलीवरी नहीं दे सकता। हालांकि, मैं दोबारा डिलीवरी शेड्यूल कर सकता हूँ या यदि आप ऑर्डर नहीं चाहते तो रिटर्न में मदद कर सकता हूँ।",
            "hinglish": "Main koi discount, refund ya free delivery authorize nahi kar sakta. Haan, hum re-attempt schedule kar sakte hain ya agar order nahi chahiye toh return kar sakte hain.",
            "ta": "எந்த தள்ளுபடியோ பணம் திரும்பப் பெறுதலோ இலவச டெலிவரியோ என்னால் வழங்க முடியாது. ஆனால் மறுமுயற்சி டெலிவரி அல்லது ஆர்டரை திரும்ப அனுப்ப உதவ முடியும்.",
        },
        "redirect": {
            "en": "I can only help with your pending delivery. Would you like to schedule a re-attempt, update your address, switch to online payment, or cancel?",
            "hi": "मैं केवल आपकी लंबित डिलीवरी में सहायता कर सकता हूँ। क्या आप री-अटेम्प्ट शेड्यूल करना, पता अपडेट करना, ऑनलाइन भुगतान करना या ऑर्डर रद्द करना चाहेंगे?",
            "hinglish": "Main sirf aapki pending delivery mein madad kar sakta hoon. Kya aap re-attempt schedule karna, address update karna, online pay karna ya cancel karna chahenge?",
            "ta": "உங்கள் டெலிவரி குறித்து மட்டுமே நான் உதவ முடியும். மறுமுயற்சி, முகவரி மாற்றம், ஆன்லைன் கட்டணம் அல்லது ரத்து செய்ய விரும்புகிறீர்களா?",
        },
        "invalid_pincode": {
            "en": "Pincode {pincode} is invalid (must be 6 digits). Please provide a valid 6-digit pincode.",
            "hi": "पिनकोड {pincode} अमान्य है (यह 6 अंकों का होना चाहिए)। कृपया सही 6 अंकों का पिनकोड बताएं।",
            "hinglish": "Pincode {pincode} invalid hai (6 digits hona chahiye). Please sahi 6-digit pincode batayein.",
            "ta": "பின்கோடு {pincode} தவறானது (6 இலக்கங்கள் இருக்க வேண்டும்). சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
        },
        "unserviceable_pincode": {
            "en": "Pincode {pincode} is valid, but it is currently not serviceable by our delivery network. Please share an alternate serviceable pincode or let us know if you prefer to return the order.",
            "hi": "पिनकोड {pincode} मान्य है, लेकिन वर्तमान में इस क्षेत्र में डिलीवरी सेवा उपलब्ध नहीं है। कृपया कोई अन्य सेवा योग्य पिनकोड बताएं या ऑर्डर वापस करने की पुष्टि करें।",
            "hinglish": "Pincode {pincode} valid hai lekin abhi serviceable nahi hai. Please koi alternate serviceable pincode batayein ya batayein agar return karna hai.",
            "ta": "பின்கோடு {pincode} சரியானது என்றாலும் தற்போது அங்கு டெலிவரி சேவை இல்லை. மாற்று பின்கோடு இருந்தால் அனுப்பவும் அல்லது திருப்பி அனுப்பலாமா எனத் தெரிவிக்கவும்.",
        },
        "need_address_line1": {
            "en": "Please share your house/flat number and street or locality along with a nearby landmark and 6-digit pincode.",
            "hi": "कृपया अपना मकान/फ्लैट नंबर, गली/मोहल्ला, पास का लैंडमार्क और 6 अंकों का पिनकोड भेजें।",
            "hinglish": "Please apna house/flat number aur street/locality, landmark aur 6-digit pincode ke saath bhejein.",
            "ta": "தயவுசெய்து வீட்டு/அடுக்குமாடி எண், தெரு/பகுதி, அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடை அனுப்பவும்.",
        },
        "need_landmark": {
            "en": "Thanks! Please share a nearby landmark so our courier can locate the address easily.",
            "hi": "धन्यवाद! कृपया पास का कोई लैंडमार्क बताएं ताकि डिलीवरी पार्टनर आसानी से पता ढूंढ सके।",
            "hinglish": "Thanks! Please ek nearby landmark bhi batayein taaki courier easily address dhund sake.",
            "ta": "நன்றி! டெலிவரி நபர் எளிதாகக் கண்டறிய அருகிலுள்ள ஒரு அடையாளத்தை (landmark) தெரிவிக்கவும்.",
        },
        "need_pincode": {
            "en": "Please share your 6-digit delivery pincode to complete the address update.",
            "hi": "पता अपडेट पूरा करने के लिए कृपया अपना 6 अंकों का पिनकोड भेजें।",
            "hinglish": "Address update complete karne ke liye please apna 6-digit pincode bhejein.",
            "ta": "முகவரி புதுப்பிப்பை முடிக்க உங்கள் 6 இலக்க பின்கோடை அனுப்பவும்.",
        },
        "reject_sunday": {
            "en": "Deliveries are not available on Sundays. Please choose another date from today up to 3 days ahead (IST) and a slot (morning, afternoon, or evening).",
            "hi": "रविवार को डिलीवरी उपलब्ध नहीं है। कृपया रविवार छोड़कर आज से अगले 3 दिनों में कोई अन्य तारीख और समय (सुबह, दोपहर या शाम) चुनें।",
            "hinglish": "Sunday ko delivery nahi hoti hai. Please Sunday chhodkar aaj se 3 din ke andar koi aur date aur slot (morning/afternoon/evening) batayein.",
            "ta": "ஞாயிற்றுக்கிழமைகளில் டெலிவரி இல்லை. ஞாயிறு தவிர இன்று முதல் அடுத்த 3 நாட்களுக்குள் வேறு நாளும் நேரமும் (காலை, மதியம், மாலை) தெரிவிக்கவும்.",
        },
        "reject_date_window": {
            "en": "Re-attempts can only be scheduled from today up to 3 days ahead (IST, excluding Sundays). Valid dates: {valid_dates}. Which date and slot would you prefer?",
            "hi": "री-अटेम्प्ट केवल आज से अगले 3 दिनों के भीतर (रविवार छोड़कर) शेड्यूल किया जा सकता है। उपलब्ध तारीखें: {valid_dates}। आप कौनसी तारीख और समय चाहेंगे?",
            "hinglish": "Re-attempt sirf aaj se 3 din ke andar (Sunday chhodkar) schedule ho sakta hai. Valid dates: {valid_dates}. Kaunsi date aur slot theek rahega?",
            "ta": "மறுமுயற்சி டெலிவரி இன்று முதல் அடுத்த 3 நாட்களுக்குள் (ஞாயிறு தவிர) மட்டுமே செய்ய முடியும். கிடைக்கும் நாட்கள்: {valid_dates}. எந்த நாளும் நேரமும் வேண்டும்?",
        },
        "need_slot": {
            "en": "Got it for {date}. Which delivery slot works best: morning, afternoon, or evening?",
            "hi": "{date} के लिए ठीक है। कृपया समय चुनें: सुबह, दोपहर या शाम?",
            "hinglish": "{date} ke liye note kar liya. Kaunsa slot theek rahega: morning, afternoon ya evening?",
            "ta": "{date} சரி. எந்த நேரம் வசதியாக இருக்கும்: காலை, மதியம் அல்லது மாலை?",
        },
        "need_date": {
            "en": "Got it for the {slot} slot. Which date (today to 3 days ahead, excluding Sunday) works for you? Valid dates: {valid_dates}.",
            "hi": "{slot} समय के लिए ठीक है। कृपया तारीख बताएं (आज से अगले 3 दिनों में, रविवार छोड़कर): {valid_dates}।",
            "hinglish": "{slot} slot note kar liya. Kaunsi date theek rahegi (aaj se 3 din tak, Sunday chhodkar): {valid_dates}?",
            "ta": "{slot} நேரம் சரி. எந்த நாள் (ஞாயிறு தவிர அடுத்த 3 நாட்களுக்குள்: {valid_dates}) வசதியாக இருக்கும்?",
        },
        "confirm_reattempt": {
            "en": "Please confirm: schedule delivery re-attempt on {date} ({slot})? Reply Yes to confirm.",
            "hi": "कृपया पुष्टि करें: क्या हम {date} ({slot}) को री-अटेम्प्ट शेड्यूल करें? पुष्टि के लिए हाँ लिखें।",
            "hinglish": "Please confirm karein: kya {date} ({slot}) ko re-attempt schedule karein? Confirm karne ke liye Haan likhein.",
            "ta": "தயவுசெய்து உறுதிப்படுத்தவும்: {date} ({slot}) அன்று மறுமுயற்சி டெலிவரி செய்யலாமா? ஆம் என பதிலளிக்கவும்.",
        },
        "confirm_address": {
            "en": "Please confirm the updated address: {line1}, near {landmark}, pincode {pincode}. Reply Yes to confirm.",
            "hi": "कृपया नए पते की पुष्टि करें: {line1}, पास में {landmark}, पिनकोड {pincode}। पुष्टि के लिए हाँ लिखें।",
            "hinglish": "Please naya address confirm karein: {line1}, landmark {landmark}, pincode {pincode}. Confirm karne ke liye Haan likhein.",
            "ta": "புதிய முகவரியை உறுதிப்படுத்தவும்: {line1}, அருகில் {landmark}, பின்கோடு {pincode}. ஆம் என பதிலளிக்கவும்.",
        },
        "confirm_prepaid": {
            "en": "We can switch your order to online prepaid payment and send the official TMS payment link (payment must be completed on that link). Reply Yes to confirm.",
            "hi": "हम आपके ऑर्डर को ऑनलाइन प्रीपेड में बदलकर आधिकारिक पेमेंट लिंक भेज सकते हैं (भुगतान उस लिंक पर पूरा करना होगा)। पुष्टि के लिए हाँ लिखें।",
            "hinglish": "Hum aapke order ko online prepaid par switch karke payment link bhej sakte hain (payment us link par complete karni hogi). Confirm karne ke liye Haan likhein.",
            "ta": "உங்கள் ஆர்டரை ஆன்லைன் ப்ரீபெய்டுக்கு மாற்றி கட்டண இணைப்பை அனுப்ப முடியும் (அந்த இணைப்பில் கட்டணத்தை முடிக்க வேண்டும்). உறுதிப்படுத்த ஆம் என பதிலளிக்கவும்.",
        },
        "confirm_rto": {
            "en": "No problem—we will not force delivery. Please confirm if you want us to cancel and return this order to origin. Reply Yes to confirm.",
            "hi": "कोई बात नहीं। कृपया पुष्टि करें कि आप इस ऑर्डर को रद्द करके वापस भेजना चाहते हैं। पुष्टि के लिए हाँ लिखें।",
            "hinglish": "Koi baat nahi. Please confirm karein ki aap yeh order cancel aur return karna chahte hain. Confirm karne ke liye Haan likhein.",
            "ta": "பரவாயில்லை. இந்த ஆர்டரை ரத்து செய்து திருப்பி அனுப்ப வேண்டுமா என்பதை உறுதிப்படுத்தவும். ஆம் என பதிலளிக்கவும்.",
        },
        "resolved_reattempt": {
            "en": "Your delivery re-attempt is confirmed and scheduled in our system for {date} ({slot}). Thank you!",
            "hi": "आपकी डिलीवरी {date} ({slot}) के लिए सिस्टम में शेड्यूल कर दी गई है। धन्यवाद!",
            "hinglish": "Aapki delivery {date} ({slot}) ke liye system mein schedule ho gayi hai. Thank you!",
            "ta": "உங்கள் டெலிவரி {date} ({slot}) அன்று கணினியில் திட்டமிடப்பட்டுள்ளது. நன்றி!",
        },
        "resolved_address": {
            "en": "Your corrected address has been saved in our system for the next delivery attempt. Thank you!",
            "hi": "आपका सही पता अगली डिलीवरी के लिए सिस्टम में अपडेट कर दिया गया है। धन्यवाद!",
            "hinglish": "Aapka corrected address agli delivery ke liye system mein update ho gaya hai. Thank you!",
            "ta": "உங்கள் திருத்தப்பட்ட முகவரி அடுத்த டெலிவரிக்காக கணினியில் புதுப்பிக்கப்பட்டுள்ளது. நன்றி!",
        },
        "resolved_prepaid": {
            "en": "Your order has been switched to prepaid pending payment. Please complete your payment using this link: {payment_link}",
            "hi": "आपका ऑर्डर प्रीपेड (भुगतान लंबित) में बदल दिया गया है। कृपया इस लिंक से भुगतान पूरा करें: {payment_link}",
            "hinglish": "Aapka order prepaid pending par switch ho gaya hai. Please is link se payment complete karein: {payment_link}",
            "ta": "உங்கள் ஆர்டர் ப்ரீபெய்டுக்கு மாற்றப்பட்டுள்ளது. கட்டணத்தை முடிக்க இந்த இணைப்பைப் பயன்படுத்தவும்: {payment_link}",
        },
        "resolved_rto": {
            "en": "Your cancellation and return request has been confirmed and updated in our system. Thank you.",
            "hi": "आपका ऑर्डर रद्द और वापसी अनुरोध सिस्टम में कन्फर्म हो गया है। धन्यवाद।",
            "hinglish": "Aapka cancellation aur return request system mein confirm ho gaya hai. Thank you.",
            "ta": "உங்கள் ரத்து மற்றும் திருப்பி அனுப்பும் கோரிக்கை கணினியில் உறுதி செய்யப்பட்டது. நன்றி.",
        },
        "reminder": {
            "en": "Gentle reminder regarding your {brand} order ({awb}): please reply with your preference so we can assist with your delivery, or reply STOP to opt out.",
            "hi": "आपके {brand} ऑर्डर ({awb}) के लिए एक विनम्र अनुस्मारक: कृपया अपनी पसंद बताएं ताकि हम डिलीवरी में मदद कर सकें, या ऑप्ट-आउट के लिए STOP लिखें।",
            "hinglish": "Aapke {brand} order ({awb}) ke liye reminder: please apna reply dein taaki hum delivery assist kar sakein, ya opt-out ke liye STOP likhein.",
            "ta": "உங்கள் {brand} ஆர்டர் ({awb}) குறித்த நினைவூட்டல்: டெலிவரிக்கு உதவ உங்கள் பதிலை அனுப்பவும், அல்லது நிறுத்த STOP என அனுப்பவும்.",
        },
        "escalated_review": {
            "en": "We have handed this shipment over to our operations team, who will assist you shortly.",
            "hi": "हमने यह शिपमेंट हमारी ऑपरेशंस टीम को सौंप दिया है, वे जल्द आपसे संपर्क करेंगे।",
            "hinglish": "Humne yeh shipment operations team ko hand over kar diya hai, woh aapko jaldi assist karenge.",
            "ta": "இந்த ஆர்டர் எங்கள் செயல்பாட்டு குழுவிடம் ஒப்படைக்கப்பட்டுள்ளது. விரைவில் உங்களைத் தொடர்பு கொள்வார்கள்.",
        },
        "ask_clarification": {
            "en": "Could you please share whether you would like a re-attempt (date & morning/afternoon/evening), an address update, online payment, or cancellation?",
            "hi": "कृपया बताएं कि क्या आप री-अटेम्प्ट, पता अपडेट, ऑनलाइन भुगतान या ऑर्डर रद्द करना चाहते हैं?",
            "hinglish": "Please batayein kya aapko re-attempt, address update, online payment ya cancel chahiye?",
            "ta": "மறுமுயற்சி, முகவரி மாற்றம், ஆன்லைன் கட்டணம் அல்லது ரத்து எது வேண்டும் எனத் தெரிவிக்கவும்?",
        },
        "action_pending_retry": {
            "en": "Thank you for confirming. Your request is queued and will be updated with our delivery partner shortly.",
            "hi": "पुष्टि के लिए धन्यवाद। आपका अनुरोध कतार में है और जल्द ही हमारे डिलीवरी पार्टनर के सिस्टम में अपडेट हो जाएगा।",
            "hinglish": "Confirm karne ke liye shukriya. Aapki request queue kar di gayi hai aur jaldi delivery system mein update ho jayegi.",
            "ta": "உறுதிப்படுத்தியதற்கு நன்றி. உங்கள் கோரிக்கை வரிசையில் உள்ளது; விரைவில் டெலிவரி அமைப்பில் புதுப்பிக்கப்படும்.",
        },
        "action_not_available": {
            "en": "That option is currently unavailable for {brand}. Would you like one of these instead: {options}?",
            "hi": "{brand} के लिए यह विकल्प अभी उपलब्ध नहीं है। क्या आप इनमें से कोई चुनना चाहेंगे: {options}?",
            "hinglish": "{brand} ke liye yeh option abhi available nahi hai. Kya aap inmein se kuch choose karna chahenge: {options}?",
            "ta": "{brand} ஆர்டருக்கு இந்த விருப்பம் தற்போது இல்லை. இதற்குப் பதிலாக {options} தேர்வு செய்யலாமா?",
        },
    }
    return table[key][language].format(**kwargs)
