"""One seasonal salutation per customer, only on a normal private inbound reply."""

import logging
import re
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from app.models.person import Identity, Person
from app.services import customer_state, names, once_per_person

_log = logging.getLogger(__name__)
_NAIROBI = timezone(timedelta(hours=3))
_START, _END = date(2027, 1, 1), date(2027, 1, 16)
_PREFIX = "new_year_2027:"
_WORDING = {
    "en": ("Happy and blessed New Year 2027", "May this year be filled with God’s grace, favour and abundant blessings."),
    "sw": ("Heri ya mwaka mpya wa 2027 wenye baraka", "Mwaka huu ujazwe neema, fadhili na baraka tele za Mungu."),
    "fr": ("Bonne et heureuse année 2027, pleine de bénédictions", "Que cette année soit remplie de la grâce, de la faveur et des abondantes bénédictions de Dieu."),
    "pt": ("Feliz e abençoado Ano Novo de 2027", "Que este ano seja repleto da graça, do favor e das abundantes bênçãos de Deus."),
    "hi": ("2027 का नव वर्ष मंगलमय और आशीषों से भरा हो", "ईश्वर की कृपा और भरपूर आशीषें इस वर्ष आप पर बनी रहें।"),
    "ar": ("عام 2027 سعيد ومبارك", "ليكن هذا العام مليئًا بنعمة الله وفضله وبركاته الوفيرة."),
    "am": ("መልካምና የተባረከ አዲስ ዓመት 2027", "ይህ ዓመት በእግዚአብሔር ጸጋና በብዙ በረከት የተሞላ ይሁን።"),
    "tl": ("Maligaya at pinagpalang Bagong Taon 2027", "Nawa’y mapuno ang taong ito ng biyaya, kabutihang-loob at masaganang pagpapala ng Diyos."),
    "es": ("Feliz y bendecido Año Nuevo 2027", "Que este año esté lleno de la gracia, el favor y las abundantes bendiciones de Dios."),
    "id": ("Selamat Tahun Baru 2027 yang penuh berkat", "Semoga tahun ini dipenuhi kasih karunia, kemurahan dan berkat Tuhan yang melimpah."),
    "ro": ("Un An Nou 2027 fericit și binecuvântat", "Fie ca acest an să fie plin de harul, bunătatea și binecuvântările din belșug ale lui Dumnezeu."),
    "bg": ("Щастлива и благословена Нова година 2027", "Нека тази година бъде изпълнена с Божията благодат, благоволение и изобилни благословения."),
    "ht": ("Bòn Ane 2027, yon ane beni", "Se pou ane sa a ranpli ak gras, favè ak anpil benediksyon Bondye."),
    "lo": ("ສະບາຍດີປີໃໝ່ 2027 ຂໍໃຫ້ເປັນປີທີ່ມີພອນ", "ຂໍໃຫ້ປີນີ້ເຕັມໄປດ້ວຍພຣະຄຸນ, ຄວາມໂປດປານ ແລະ ພຣະພອນອັນອຸດົມຂອງພຣະເຈົ້າ."),
    "it": ("Felice e benedetto Anno Nuovo 2027", "Che quest’anno sia colmo della grazia, del favore e delle abbondanti benedizioni di Dio."),
    "ne": ("नयाँ वर्ष २०२७ को शुभकामना र आशिष्", "यो वर्ष परमेश्वरको अनुग्रह, कृपा र प्रशस्त आशिषले भरिपूर्ण होस्।"),
    "ru": ("Счастливого и благословенного Нового 2027 года", "Пусть этот год будет наполнен Божьей благодатью, благоволением и обильными благословениями."),
    "si": ("සුබ හා ආශීර්වාද ලත් 2027 නව වසරක් වේවා", "මෙම වසර දෙවියන් වහන්සේගේ කරුණාවෙන්, අනුග්‍රහයෙන් හා බහුල ආශීර්වාදවලින් පිරේවා."),
    "uk": ("Щасливого та благословенного Нового 2027 року", "Нехай цей рік буде сповнений Божої благодаті, прихильності та рясних благословень."),
    "vi": ("Chúc mừng năm mới 2027 đầy phước lành", "Nguyện năm nay tràn đầy ân điển, sự ưu ái và phước lành dồi dào của Chúa."),
    "af": ("’n Gelukkige en geseënde Nuwejaar 2027", "Mag hierdie jaar gevul wees met God se genade, guns en oorvloedige seëninge."),
    "cs": ("Šťastný a požehnaný nový rok 2027", "Kéž je tento rok naplněn Boží milostí, přízní a hojným požehnáním."),
    "da": ("Godt og velsignet nytår 2027", "Må dette år være fyldt med Guds nåde, velvilje og rige velsignelser."),
    "de": ("Ein frohes und gesegnetes neues Jahr 2027", "Möge dieses Jahr von Gottes Gnade, Gunst und reichem Segen erfüllt sein."),
    "hu": ("Boldog és áldott 2027-es új évet", "Legyen ez az év tele Isten kegyelmével, jóindulatával és bőséges áldásával."),
    "ln": ("Mbula ya sika 2027 ya esengo mpe ya mapamboli", "Tika ete mbula oyo etonda na ngolu, bolamu mpe mapamboli mingi ya Nzambe."),
    "mg": ("Tratry ny taona vaovao 2027 feno fitahiana", "Enga anie ity taona ity ho feno ny fahasoavana, ny fankasitrahana ary ny fitahian’Andriamanitra be dia be."),
    "ml": ("സന്തോഷവും അനുഗ്രഹവും നിറഞ്ഞ 2027 പുതുവത്സരാശംസകൾ", "ഈ വർഷം ദൈവത്തിന്റെ കൃപയും പ്രീതിയും സമൃദ്ധമായ അനുഗ്രഹങ്ങളും നിറഞ്ഞതാകട്ടെ."),
    "my": ("ပျော်ရွှင်ပြီး ကောင်းချီးမင်္ဂလာပြည့်ဝသော ၂၀၂၇ နှစ်သစ်ဖြစ်ပါစေ", "ဤနှစ်တွင် ဘုရားသခင်၏ ကျေးဇူးတော်၊ မျက်နှာသာတော်နှင့် ကြွယ်ဝသော ကောင်းချီးများ ပြည့်ဝပါစေ။"),
    "om": ("Baga bara haaraa 2027 gammachuu fi eebba qabu geessan", "Barri kun ayyaana, tolaa fi eebba Waaqayyoo baay’eedhaan haa guutamu."),
    "ta": ("மகிழ்ச்சியும் ஆசீர்வாதமும் நிறைந்த 2027 புத்தாண்டு வாழ்த்துகள்", "இந்த ஆண்டு தேவனின் கிருபை, தயவு மற்றும் நிறைவான ஆசீர்வாதங்களால் நிரம்பியதாக இருக்கட்டும்."),
    "te": ("సంతోషకరమైన, ఆశీర్వాదకరమైన 2027 నూతన సంవత్సర శుభాకాంక్షలు", "ఈ సంవత్సరం దేవుని కృప, దయ మరియు సమృద్ధియైన ఆశీర్వాదాలతో నిండియుండుగాక."),
    "tw": ("Afehyia pa 2027, afe a nhyira wom", "Onyankopɔn adom, n’ayamye ne ne nhyira bebree nhyɛ afe yi ma."),
    "ur": ("نیا سال 2027 خوشیوں اور برکتوں سے بھرپور ہو", "دعا ہے کہ یہ سال خدا کے فضل، مہربانی اور بے شمار برکتوں سے بھر جائے۔"),
    "zu": ("Unyaka omusha ka-2027 omuhle nobusisekile", "Sengathi lo nyaka ungagcwala umusa, isihawu nezibusiso ezichichimayo zikaNkulunkulu."),
    "zh": ("2027 新年快乐，蒙福满满", "愿这一年充满上帝的恩典、眷顾和丰盛的祝福。"),
    "nl": ("Een gelukkig en gezegend nieuwjaar 2027", "Moge dit jaar vervuld zijn van Gods genade, gunst en overvloedige zegeningen."),
}
_OPENING = re.compile(
    r"^(?:good (?:morning|afternoon|evening|day)|hello|hi|habari(?: za (?:asubuhi|mchana|jioni))?"
    r"|bonjour|bonsoir|olá|praise God|praise the Lord|shalom"
    r"|happy (?:and blessed )?new year(?: 2027)?(?: to you too)?"
    r"|heri ya mwaka mpya(?: wa 2027)?|bonne année(?: 2027)?|feliz ano novo(?: de 2027)?"
    r"|kumusta(?: po)?|kamusta(?: po)?|magandang (?:umaga|hapon|gabi)(?: po)?"
    r"|hola|buenos días|buenas tardes|buenas noches|selamat (?:pagi|siang|sore|malam)"
    r"|नमस्ते|सुप्रभात|शुभ संध्या|जय मसीह की|صباح الخير|مساء الخير|مرحبًا|مرحبا|السلام عليكم"
    r"|ሰላም|እንደምን አደሩ)(?=[\s,.!،।።؟؟]|$)",
    re.IGNORECASE,
)


def active(now: datetime | None = None) -> bool:
    today = (now or datetime.now(timezone.utc)).astimezone(_NAIROBI).date()
    return _START <= today < _END


def salutation(name: str | None, state: dict | None = None) -> str:
    return names.address_name(name, state)


def greeting(language: str, name: str) -> str:
    title, wish = _WORDING[language]
    return f"{title}{', ' + name if name else ''}! {wish}"


async def preferred_language(person: Person, inbound: str, reply: str) -> str | None:
    return await customer_state.preferred_language(person, inbound, reply)


def without_opening(reply: str, name: str) -> str:
    """Remove an ordinary salutation only when its boundary is explicit."""
    text = reply.strip()
    match = _OPENING.match(text)
    if not match:
        return text
    rest = text[match.end():].lstrip()
    if name:
        # Preserve the reply's substance, including names mentioned in it.
        for address in (name, name.split()[-1]):
            named = re.match(r"^[,،]?\s*" + re.escape(address) + r"(?=[,.!،।።\s]|$)", rest, re.I)
            if named:
                rest = rest[named.end():].lstrip()
                break
    if rest and rest[0] not in ",.!،।።":
        return text
    rest = rest.lstrip(" ,.!،।።\n")
    if rest:
        return rest[0].upper() + rest[1:]
    return ""


async def _reserve(db, person_id) -> bool:
    return await once_per_person.reserve(db, person_id, _PREFIX)


async def _already_reserved(db, person_id) -> bool:
    return await once_per_person.already_reserved(db, person_id, _PREFIX)


async def decorate(channel: str, key: str, inbound: str, reply: str, facts: dict, *, validate=None) -> str:
    """Reserve one attempt before delivery; a failure here leaves the reply intact.

    A send with an uncertain provider outcome must not reissue the blessing.
    Identity and language are already established by the normal inbound path.
    """
    if not facts.get("seasonal_greeting") or not active() or not reply.strip():
        return reply
    try:
        from app.database import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            person = await db.scalar(
                select(Person).join(Identity, Identity.person_id == Person.id).where(
                    Identity.channel == channel, Identity.external_id == key,
                    Person.merged_into_id.is_(None),
                ))
            if person is None:
                return reply
            # An existing reservation also avoids an unnecessary language read
            # on every later turn. The atomic insert remains the race guard.
            if await _already_reserved(db, person.id):
                return reply
            language = customer_state.normalize_language(facts.get("reply_language")) or await preferred_language(person, inbound, reply)
            if language not in _WORDING or not customer_state.decoration_language_matches(reply, language):
                return reply
            facts["reply_language"] = language
            name = salutation(person.display_name, person.state)
            # Check the proposed composition before consuming the one-time
            # reservation. Unknown provider outcomes still must not retry it.
            seasonal = greeting(language, name)
            body = without_opening(reply, name)
            candidate = reply if reply.startswith(seasonal) else seasonal + ("\n\n" + body if body else "")
            if validate is not None and not validate(candidate):
                return reply
            if not active() or not await _reserve(db, person.id):
                return reply
            await db.commit()
        return candidate
    except Exception as exc:
        _log.warning("Seasonal greeting unavailable (%s)", type(exc).__name__)
        return reply
