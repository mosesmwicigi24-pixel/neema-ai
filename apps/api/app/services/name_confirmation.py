"""A single, optional name-confirmation question on a normal private reply."""

import logging

from sqlalchemy import select

from app.models.person import Identity, Person
from app.services import customer_state, names, once_per_person

_log = logging.getLogger(__name__)
_PREFIX = "customer_name_question:"
_QUESTIONS = {
    "en": "What name would you like us to use when we keep in touch with you?",
    "sw": "Ungependa tukuitaje tunapowasiliana nawe siku zijazo?",
    "fr": "Quel nom souhaitez-vous que nous utilisions pour nos prochains échanges ?",
    "pt": "Que nome gostaria que usássemos nos nossos próximos contactos?",
    "tl": "Ano po ang pangalan na nais ninyong gamitin namin sa susunod nating pag-uusap?",
    "es": "¿Con qué nombre prefiere que nos dirijamos a usted en nuestras próximas conversaciones?",
    "id": "Nama apa yang Anda ingin kami gunakan saat berkomunikasi dengan Anda nanti?",
    "hi": "आगे आपसे बातचीत करते समय हम आपको किस नाम से संबोधित करें?",
    "ar": "ما الاسم الذي تفضل أن نناديك به في تواصلنا مستقبلاً؟",
    "am": "ለወደፊት ስንገናኝ በምን ስም እንድንጠራዎት ይፈልጋሉ?",
    "ro": "Cu ce nume doriți să ne adresăm dumneavoastră în conversațiile viitoare?",
    "bg": "С какво име предпочитате да се обръщаме към Вас занапред?",
    "ht": "Ki non ou ta renmen nou itilize lè n ap kominike avèk ou alavni?",
    "lo": "ເມື່ອພວກເຮົາຕິດຕໍ່ຫາທ່ານໃນອະນາຄົດ ທ່ານຢາກໃຫ້ເອີ້ນທ່ານວ່າຫຍັງ?",
    "it": "Con quale nome preferisce che ci rivolgiamo a lei nelle prossime conversazioni?",
    "ne": "आगामी कुराकानीमा हामीले तपाईंलाई कुन नामले सम्बोधन गरौँ?",
    "ru": "Как к Вам лучше обращаться в наших дальнейших беседах?",
    "si": "ඉදිරියේදී අප ඔබ සමඟ කතා කරන විට ඔබව කුමන නමකින් අමතන්නද?",
    "uk": "Як до Вас краще звертатися в наших подальших розмовах?",
    "vi": "Chúng tôi nên gọi quý khách bằng tên nào trong những lần trao đổi sau?",
    "af": "Watter naam verkies u dat ons gebruik wanneer ons weer met u gesels?",
    "cs": "Jakým jménem si přejete, abychom Vás při příštích rozhovorech oslovovali?",
    "da": "Hvilket navn vil du gerne have, at vi bruger, når vi taler sammen fremover?",
    "de": "Mit welchem Namen dürfen wir Sie bei unseren nächsten Gesprächen ansprechen?",
    "hu": "Milyen néven szólíthatjuk Önt a jövőbeni beszélgetéseink során?",
    "ln": "Olingi tobenga yo na nkombo nini na masolo na biso na mikolo ekoya?",
    "mg": "Inona no anarana tianao hiantsoanay anao amin'ny fifampiresahana manaraka?",
    "ml": "ഇനിയും നിങ്ങളുമായി സംസാരിക്കുമ്പോൾ ഏത് പേരിൽ നിങ്ങളെ അഭിസംബോധന ചെയ്യണം?",
    "my": "နောင်တွင် ဆက်သွယ်စကားပြောသည့်အခါ မည်သည့်နာမည်ဖြင့် ခေါ်ဆိုရမည်နည်း?",
    "om": "Yeroo itti aanu isin waliin haasofnu maqaa kamiin isin waamuu feettu?",
    "ta": "இனி உங்களுடன் பேசும்போது எந்தப் பெயரில் உங்களை அழைக்க விரும்புகிறீர்கள்?",
    "te": "ఇకపై మీతో మాట్లాడేటప్పుడు మిమ్మల్ని ఏ పేరుతో సంబోధించాలి?",
    "tw": "Sɛ yɛne wo bɔ nkɔmmɔ bio a, din bɛn na wopɛ sɛ yɛde frɛ wo?",
    "ur": "آئندہ بات چیت میں ہم آپ کو کس نام سے مخاطب کریں؟",
    "zu": "Yiliphi igama ongathanda silisebenzise uma sixhumana nawe esikhathini esizayo?",
    "zh": "今后与您联系时，我们应该如何称呼您？",
    "nl": "Met welke naam mogen we u in onze volgende gesprekken aanspreken?",
}


def needs_confirmation(name: str | None, state: dict | None = None) -> bool:
    known = names.decide(state)
    if known and known.get("level") in ("stated", "confirmed"):
        return False
    return bool(name and not names.address_name(name, state))


async def decorate(channel: str, key: str, inbound: str, reply: str, facts: dict, *, validate=None) -> str:
    if not facts.get("name_confirmation") or not reply.strip():
        return reply
    # A sales or support question already needs the customer's attention;
    # defer the optional name question without spending its one-time reservation.
    if any(mark in reply for mark in ("?", "？", "؟")):
        return reply
    try:
        from app.database import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            person = await db.scalar(select(Person).join(Identity, Identity.person_id == Person.id).where(
                Identity.channel == channel, Identity.external_id == key, Person.merged_into_id.is_(None)))
            if person is None or not needs_confirmation(person.display_name, person.state):
                return reply
            if await once_per_person.already_reserved(db, person.id, _PREFIX):
                return reply
            language = customer_state.normalize_language(facts.get("reply_language")) or await customer_state.preferred_language(person, inbound, reply)
            question = _QUESTIONS.get(language)
            if question is None or not customer_state.decoration_language_matches(reply, language):
                return reply
            facts["reply_language"] = language
            if language == "en" and names.profile_alias(person.display_name):
                question = f'Your profile shows “{person.display_name}”. {question}'
            candidate = reply.rstrip() + "\n\n" + question
            if validate is not None and not validate(candidate):
                return reply
            if not await once_per_person.reserve(db, person.id, _PREFIX):
                return reply
            await db.commit()
        return candidate
    except Exception as exc:
        _log.warning("Customer name confirmation unavailable (%s)", type(exc).__name__)
        return reply
