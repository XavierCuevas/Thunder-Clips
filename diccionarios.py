"""Mega Diccionario de Jergas Urbanas (ES / EN) para Whisper y Gemini.
Permite activar/desactivar países e idiomas (RD, PR, Colombia, México, Argentina, España, Chile, Venezuela, Perú, Cuba, USA, UK)
para maximizar la precisión de subtítulos en entrevistas, música urbana, gaming, streaming y podcasts.
"""
from __future__ import annotations

# Jergas y modismos urbanos clasificados por país/región (ES + EN: calle, gaming, trap, streaming, podcasts)
DICCIONARIOS_PAISES: dict[str, dict] = {
    "DO": {
        "nombre": "República Dominicana",
        "bandera": "🇩🇴",
        "descripcion": "Dembow, podcasts urbanos, calle y expresiones dominicanas",
        "terminos": [
            "klk", "qué lo qué", "de lo mío", "dembow", "teteo", "coro", "tíguere", "popi", "wawawa", "wa wa wa",
            "capea", "pampara", "quillao", "pila", "chapiadora", "canchánchán", "vaina", "to' el mundo",
            "pa' lante", "colmado", "alofoke", "santiago matías", "palomo", "mangue", "desacatao",
            "lambón", "privar", "guayando", "maicero", "concho", "boche", "rabioso", "jevito",
            "mata de coco", "privando en fino", "chiste", "paquetazo", "frékiti", "dar cotorra", "cotorra",
            "en olla", "diache", "coño", "ya tú sabe", "tá to", "tá to bien", "dime a ver", "manito",
            "de to' to'", "privando en bacano", "coro bacano", "darle pa'lla", "mangar", "bulto",
            "soltar en banda", "darle banda", "chercha", "motoconcho", "chin", "un chin", "jeva",
            "aficiao", "guillao", "brechero", "dar muela", "muela", "un fly", "barrial", "chapeo",
            "montadera", "prendio", "el alfa", "rochy", "yailin", "bulin", "chimbala", "el mayor clásico",
            "la para", "estar en la para", "frenar", "metérsela", "estar desacatao", "medio pollo",
            "un fiao", "buitre", "tirar pulla", "pulla", "chismoteo", "dar carpeta", "cogerlo suave",
            "palomazo", "bajarle algo", "tigueraque", "coro sano", "fundillo", "estar capeando",
            "privar en malo", "charlatán", "la pampara prendía", "de paquete", "aficiao hasta las cachas",
            "chulería", "dar paquete", "estar chivo", "hacer bulto", "metemano", "pique", "qué pique",
            "dar brega", "muérgano", "un jumo", "estar jarto", "jablador", "embuste", "dar lija"
        ]
    },
    "PR": {
        "nombre": "Puerto Rico",
        "bandera": "🇵🇷",
        "descripcion": "Trap latino, reggaetón, caserío y modismos boricuas",
        "terminos": [
            "acicalao", "bellaqueo", "bichote", "bregar", "caco", "caserío", "charro", "choli",
            "corillo", "guillao", "jangueo", "lambebicho", "mai", "pai", "mahón", "malianteo",
            "nebuleo", "pichea", "rankiao", "saoco", "tiraera", "yal", "zafacón", "frontear",
            "piquete", "perreo", "al garete", "bellaco", "gata", "enfiebrao", "embustero", "boricua",
            "joseador", "josear", "maliante", "puñeta", "chota", "chotear", "meter cabra", "roncar",
            "no ronques", "estar set", "tripear", "bellaquera", "guillarse", "meter feca", "feca",
            "estar pelao", "dar pon", "picheo", "fronteo", "bellacoso", "meter presión", "fuego a la lata",
            "duro", "la movie", "en el bote", "zafao", "jangwear", "guillaera", "corillazo", "flow",
            "bad bunny", "anuel", "rauw", "myke towers", "daddy yankee", "eladio carrión",
            "cosculluela", "coscu", "arcángel", "tempo", "kendo", "luar la l", "bryant myers", "darell", "jhayco", "ozuna", "miky woodz",
            "chamaquito", "chata", "tirar beef", "tirar la mala", "estar enfangao", "meter mano",
            "pal carajo", "weno", "guayete", "encendido", "bicho", "coroto", "dar corriente",
            "montar la pura", "hacer el aguaje", "la grasa", "to el piquete", "pégate", "guayando hebilla",
            "dar papaya", "estar guillao", "meter turbo", "en baja", "rompiendo", "dando cátedra"
        ]
    },
    "CO": {
        "nombre": "Colombia",
        "bandera": "🇨🇴",
        "descripcion": "Expresiones paisas, caleñas, bogotanas y urbanas de Colombia",
        "terminos": [
            "parce", "parcero", "parcera", "chimba", "chimbita", "gonorrea", "bacano", "berraquera",
            "pisco", "lucas", "boleta", "desparchado", "farra", "guaro", "nea", "visaje", "pelao",
            "pola", "qué chimba", "parche", "traga", "verraco", "culicagado", "chichipato", "gomelo",
            "paila", "mor", "entucar", "dar lora", "meter pata", "severo", "qué boleta", "estar paila",
            "tragado", "calentura", "meterle la ficha", "qué nota", "chicanear", "dar papaya",
            "papaya puesta", "casposo", "chicanero", "chunchurria", "culillo", "estar moscas", "guache",
            "abrir del parche", "chimbeada", "chimbear", "entucao", "visajoso", "chorro", "chirrete",
            "tombo", "luca", "una luca", "pisa suave", "feid", "karol g", "maluma", "blessd", "ryan castro",
            "chimba de parche", "tirar caja", "hacer la vuelta", "la vuelta", "estar mamado", "berraquito",
            "avispao", "estar mosca", "asolapao", "chichigua", "dar pantalla", "estar tragao", "chicanero",
            "westcol", "medallo", "medellín", "streamer", "kick", "donación", "tts", "nocaut", "la w", "pereira7"
        ]
    },
    "MX": {
        "nombre": "México",
        "bandera": "🇲🇽",
        "descripcion": "Corridos tumbados, modismos mexicanos y jerga de barrio",
        "terminos": [
            "wey", "güey", "chido", "no mames", "neta", "pedo", "chavo", "chela", "bronca", "feria",
            "morra", "morro", "carnal", "rifado", "culero", "pinche", "putazo", "paro", "jalada",
            "desmadre", "chale", "a huevo", "compa", "agüitado", "fresa", "cholo", "cabrón", "coto",
            "mamada", "mamón", "tirar paro", "al tiro", "bélico", "belicón", "alucín", "los corridos",
            "peso pluma", "natanael", "nata", "jalar", "pistear", "un pomo", "la chota", "estar hasta la madre",
            "qué pedo", "qué onda", "me vale madres", "rifarse", "chingar", "chingón", "chingadera",
            "la troca", "el cantón", "tirar esquina", "naco", "desmadroso", "cheve", "estar ruco",
            "ruco", "paro loco", "junior h", "fuerza regida", "morritas", "mandilón", "hacer el paro",
            "agarrar la peda", "andar pedo", "dar ride", "estar cañón", "valedor", "tirar carrilla", "carrilla"
        ]
    },
    "AR": {
        "nombre": "Argentina",
        "bandera": "🇦🇷",
        "descripcion": "Trap argentino, freestyle, streaming, RKT y lunfardo",
        "terminos": [
            "che", "boludo", "pelotudo", "quilombo", "chabón", "mina", "guacho", "chamuyar", "pibe",
            "birra", "posta", "bondi", "laburo", "careta", "bardear", "re piola", "ortiba", "gil",
            "facha", "mango", "bajón", "cheto", "turro", "zarpado", "rescatate", "chamuyo", "manija",
            "qué onda", "al palo", "estar en una", "corte", "gede", "gediento", "rancho", "wacho",
            "cheto mal", "atr", "a todo ritmo", "cumbia 420", "rkt", "duki", "bizarrap", "tiago pzk",
            "lit killah", "re manija", "tenerla clara", "tirar la posta", "re flashero", "flashear",
            "escabio", "escabiar", "re loco", "re mil", "loro", "alto quilombo", "mandale mecha", "mecha",
            "spreen", "coscu", "la posta", "estar al horno", "bancar", "hacer la segunda", "irse al pasto",
            "romperla", "re manija", "colgar", "dormir la siesta", "estar manija", "alto viaje", "tirar hate"
        ]
    },
    "ES": {
        "nombre": "España",
        "bandera": "🇪🇸",
        "descripcion": "Península completa: Madrid, Andalucía, Cataluña, Valencia, Galicia, Canarias, País Vasco y Drill urbano",
        "terminos": [
            # Expresiones generales y coloquiales peninsulares
            "chaval", "chavala", "tío", "tía", "pasta", "flipar", "flipando", "molar", "mola mazo", "guay",
            "curro", "currar", "hostia", "dar una hostia", "pavo", "pavas", "rayarse", "estar rayado",
            "chapa", "dar la chapa", "resaca", "potra", "cutre", "marrón", "menudo marrón", "coña", "de coña",
            "borde", "petarlo", "canteo", "tocho", "peña", "movida", "dar el cante", "pillar", "liarla",
            "liarla parda", "de locos", "en plan", "canela en rama", "partirse el culo", "flipando en colores",
            "dar vergüenza ajena", "buga", "kinki", "flipas", "estar petado", "to guapo", "que flipas",
            "hacer un simpa", "pringao", "parguela", "empanao", "acabar como las grecas", "flipar pepinillos",
            "irse de madre", "cero coma", "en un plis", "dar la nota", "dar el palo", "irse la pinza",

            # Madrid y zona centro
            "mazo", "movidón", "dabuti", "da buten", "fetén", "chavalada", "tronco", "tronca", "abrirse",
            "estar al loro", "kel", "keli", "chachi", "pibón", "garito", "dar un toque", "marronazo",
            "careto", "sobar", "sobando", "pillar cacho", "hacer botellón", "estar to ciego",

            # Andalucía (Sevilla, Cádiz, Málaga, Granada, etc.)
            "illo", "quillo", "chiquillo", "no ni ná", "noniná", "miarma", "pechá", "hacer la 13-14",
            "jiñarse", "coraje", "dar coraje", "esaborío", "malaje", "pisha", "picha", "carajote",
            "saborío", "engorilarse", "bulla", "meter bulla", "bullaera", "arfavó", "estar al liquindoi",
            "guanipeo", "chumino", "jopo", "dar jopo", "embarcar", "quedarse frito", "apamplao", "cipote",

            # Cataluña y Barcelona
            "nano", "tete", "nene", "palique", "burlao", "dar palo", "molón", "chachi piruli", "fardón",
            "manifa", "bule", "guiri", "tontolaba", "bocachancla", "fardar",

            # Comunidad Valenciana y Levante
            "tete", "teta", "xe", "comboi", "cremaet", "bufa", "desfase", "figa", "de categoría",
            "fartón", "bufao", "choto", "che", "espenta",

            # Galicia
            "morriña", "galopín", "carallo", "manda carallo", "riquiño", "fariña", "esmorga", "chuvasco",
            "pailán", "ghicho", "bico", "carallada",

            # Islas Canarias
            "chacho", "muchacho", "guagua", "fleje", "un fleje", "cotufo", "magua", "fisco", "cambado",
            "choni", "aguita", "ño", "ñoss", "pelete", "emboste", "enyesque", "totizo", "singao", "machango",

            # País Vasco / Norte
            "aupa", "aúpa", "agur", "txikito", "poteo", "borroka", "koadrila", "goxoki", "zorionak", "txiki",

            # Escena Drill, Trap y Música Urbana de España
            "mdlr", "mec de la rue", "morad", "beny jr", "skinny flex", "callejonero", "la lleca",
            "chuleo", "estar finos", "josear la vida", "los de la l", "bloque", "los del patio",
            "menas", "dar jarabe", "la pasma", "los maderos", "quevedo", "c tangana", "rosalía",
            "delaossa", "ayax", "prok", "fernandocosta", "hard gz", "kaydy cain", "yung beef"
        ]
    },
    "CL": {
        "nombre": "Chile",
        "bandera": "🇨🇱",
        "descripcion": "Urbano chileno, trap de Santiago, modismos y jergas populares",
        "terminos": [
            "weón", "weona", "cachai", "bacán", "po", "al tiro", "carrete", "fome", "cuico", "flaite",
            "pololo", "polola", "luca", "zarpao", "cabro", "caleta", "aperrar", "barsa", "la raja",
            "hacer la pata", "pasarlo chancho", "choro", "andar pato", "tener perso", "estar picao",
            "care palo", "sacar la chucha", "la mea volá", "estar en la volá", "chochete", "piola",
            "pasar piola", "de vio", "los de vio", "estar brígido", "brígido", "la cagó", "carretear",
            "pal hoyo", "qué cuático", "cuático", "tatequieto", "julero", "lorea", "lorear", "pololear",
            "cris mj", "standly", "pablo chill-e", "mandarse un condoro", "estar embalao", "tirar la talla",
            "a pata pelá", "meter color", "dar jugo", "engrupir", "andar con la caña"
        ]
    },
    "VE": {
        "nombre": "Venezuela",
        "bandera": "🇻🇪",
        "descripcion": "Modismos urbanos, rap venezolano y expresiones coloquiales",
        "terminos": [
            "chamo", "chama", "pana", "chévere", "arrecho", "ladilla", "coroto", "burda", "convive",
            "mamagüevo", "chimbo", "beta", "carajo", "sifrino", "chamba", "bululú", "pajuo", "chalequeo",
            "gafo", "guayabo", "curda", "fino", "dar la cola", "estar pelando", "qué beta", "brutal",
            "qué ladilla", "estar prendido", "echar vaina", "qué molleja", "naguarara", "el mío",
            "menor", "choro", "bajarle dos", "estar mosca", "tremendo beta", "estar limpio", "un pelo",
            "echa el cuento", "cálate esa", "estar enchufado", "vacílalo", "de pinga", "canserbero", "neutro shorty",
            "dar la lata", "dar papaya", "guachafita", "estar pelao", "echar los perros", "parar bola"
        ]
    },
    "PE": {
        "nombre": "Perú",
        "bandera": "🇵🇪",
        "descripcion": "Jerga urbana limeña, criollo y modismos callejeros de Perú",
        "terminos": [
            "causa", "pata", "pisco", "pe'", "pituco", "choche", "asu mare", "pacharaco", "jerga",
            "jato", "chela", "lúcuma", "conchudo", "estar aguja", "misio", "chamba", "ficho", "bacán",
            "paltearse", "palta", "qué palta", "meter letra", "a la firme", "estar al toque", "chibolo",
            "chibola", "pirañita", "manyas", "qué fue", "arranca nomás", "parla", "alucina", "tirar combo",
            "qué paltaza", "estar mosca", "roche", "qué roche", "chochera", "tirar maicito", "calato",
            "hacer la taba", "hacer hora", "tirar pana", "arrancao", "tirar cintura", "dar bola"
        ]
    },
    "CU": {
        "nombre": "Cuba",
        "bandera": "🇨🇺",
        "descripcion": "Movimiento Reparto, expresiones habaneras y jerga cubana urbana",
        "terminos": [
            "asere", "qué bolá", "yuma", "acere", "monina", "fula", "talla", "qué vuelta", "templao",
            "chivichana", "guapo", "repartero", "el taiger", "chocolate mc", "kimiko", "wao", "pincha",
            "botar la casa por la ventana", "estar fula", "coger lucha", "un palo", "botar chispa",
            "estar volao", "volao", "qué pipa", "tremendo paquete", "tirar un cabo", "estar en candela",
            "dar muela", "tremendo tembleque", "guapería", "reparto", "un mango", "tirar la mala", "estar en la talla",
            "coger botella", "estar en la tea", "guarachar", "echar un pie", "dar la patada", "despelote"
        ]
    },
    "US": {
        "nombre": "English (US / Streaming)",
        "bandera": "🇺🇸",
        "idioma": "en",
        "descripcion": "US slang, Twitch/Kick/YouTube streaming, gaming, podcasts, and hip-hop",
        "terminos": [
            "bro", "bruh", "no cap", "cap", "fr", "for real", "lowkey", "highkey", "bet", "deadass",
            "ong", "on god", "fam", "vibe", "valid", "mid", "bussin", "fire", "lit", "goat", "goated",
            "cooked", "let him cook", "cooking", "aura", "crash out", "glazing", "glaze", "rizz",
            "delulu", "slay", "sus", "sheesh", "based", "cringe", "ratio", "L take", "W take",
            "huge W", "massive L", "chat", "clip that", "clip farming", "pog", "poggers", "copium",
            "kappa", "kekw", "monkaS", "clutch", "choke", "choked", "sweaty", "tryhard", "diff",
            "skill issue", "nerf", "buff", "meta", "OP", "GG", "ez", "rage quit", "stream sniping",
            "one shot", "cracked", "bot", "trolling", "griefing", "speedrun", "main character",
            "unhinged", "wild", "insane", "crazy", "say less", "my bad", "pull up", "locked in",
            "type shit", "tripping", "tweaking", "fumbled", "cooked him", "sold", "throwing",
            "kai cenat", "ishowspeed", "speed", "xqc", "adin ross", "caseoh", "jynxzi", "sketch",
            "mrbeast", "ludwig", "hasan", "asmongold", "shroud", "ninja", "pokimane", "valkyrae",
            "joe rogan", "lex fridman", "podcast", "twitch", "kick", "tiktok", "shorts", "reels"
        ]
    },
    "UK": {
        "nombre": "English (UK / Street)",
        "bandera": "🇬🇧",
        "idioma": "en",
        "descripcion": "UK slang, London drill, British YouTube, football, and podcast banter",
        "terminos": [
            "mate", "bruv", "innit", "mandem", "bare", "peng", "peak", "allow it", "wagwan",
            "blud", "ting", "leng", "gassed", "pattern", "wasteman", "cheeky", "banter", "proper",
            "lad", "lads", "mental", "madness", "sorted", "cheers", "knackered", "gutted", "chuffed",
            "fuming", "raging", "banging", "class", "top bins", "tekky", "balling", "calm", "safe",
            "long", "dead", "jarring", "wet", "beg", "neek", "pagan", "ops", "ends", "whip",
            "creps", "garms", "peng ting", "man like", "you get me", "say wallahi", "wallahi",
            "ksi", "sidemen", "w2s", "miniminter", "behzinga", "zerkaa", "tbjzl", "vikkstar",
            "beta squad", "chunkz", "niko omilana", "filly", "central cee", "stormzy", "dave",
            "skepta", "aj tracey", "premier league", "footy"
        ]
    }
}

CODIGOS_INGLES = {"US", "UK"}
CODIGOS_ESPANOL = {k for k in DICCIONARIOS_PAISES.keys() if k not in CODIGOS_INGLES}

# Todos los códigos habilitados por defecto (ES + EN)
PAISES_POR_DEFECTO = list(DICCIONARIOS_PAISES.keys())


def obtener_glosario_combinado(
    paises_activos: list[str] | None = None,
    personalizado: str = "",
    idioma: str | None = None,
) -> str:
    """Retorna una lista combinada de términos para Whisper/Gemini en base a los países activos.
    Si se especifica idioma ('es' o 'en'), filtra únicamente las regiones de ese idioma para no mezclar jergas."""
    if paises_activos is None or len(paises_activos) == 0:
        paises_activos = PAISES_POR_DEFECTO

    idioma_l = (idioma or "").strip().lower()
    terminos: list[str] = []
    for cod in paises_activos:
        cod_upper = cod.strip().upper()
        if cod_upper in DICCIONARIOS_PAISES:
            reg_lang = DICCIONARIOS_PAISES[cod_upper].get("idioma", "es")
            if idioma_l.startswith("en") and reg_lang != "en":
                continue
            if idioma_l.startswith("es") and reg_lang != "es":
                continue
            terminos.extend(DICCIONARIOS_PAISES[cod_upper]["terminos"])

    # Agregar palabras personalizadas del usuario si existen
    if personalizado:
        extras = [p.strip() for p in personalizado.replace("\n", ",").split(",") if p.strip()]
        terminos.extend(extras)

    # Eliminar duplicados preservando orden
    unicos = list(dict.fromkeys(terminos))
    return ", ".join(unicos)


def obtener_prompt_whisper(
    paises_activos: list[str] | None = None,
    personalizado: str = "",
    estilo: str = "general",
    idioma: str = "es",
) -> str:
    """Genera un initial_prompt conciso y seguro para Faster-Whisper (< 220 caracteres).
    Soporta español e inglés sin mezclar jergas entre idiomas."""
    extras = [p.strip() for p in str(personalizado or "").replace("\n", ",").split(",") if p.strip()][:6]
    estilo_l = str(estilo or "general").strip().lower()
    idioma_l = str(idioma or "es").strip().lower()

    if idioma_l.startswith("en"):
        activos_set = {c.strip().upper() for c in (paises_activos or PAISES_POR_DEFECTO)}
        muestras_en: list[str] = list(extras[:4])
        if "US" in activos_set:
            muestras_en.extend(["bro", "no cap", "lowkey", "clutch", "chat", "cooked", "goated"])
        if "UK" in activos_set:
            muestras_en.extend(["mate", "bruv", "innit", "banter", "mandem"])
        unicos_en = list(dict.fromkeys(muestras_en))[:10]
        if unicos_en:
            return f"Natural spoken English with clear punctuation and slang: {', '.join(unicos_en)}."
        return "Natural, accurate spoken English with clear punctuation and proper nouns."

    if estilo_l == "alofoke":
        top_samples = extras[:3] + [
            "klk", "dembow", "tíguere", "alofoke", "santiago matías", "coscu", "anuel", "jota", "boche"
        ]
        fragmento = ", ".join(dict.fromkeys(top_samples))
        return f"Transcripción fiel en español urbano y reality show: {fragmento}."
    if extras:
        return f"Transcripción natural en español con puntuación clara. Términos clave: {', '.join(extras)}."
    return "Transcripción natural, precisa y en español claro, respetando puntuación y nombres propios."


def obtener_info_paises(paises_activos: list[str] | None = None) -> list[dict]:
    """Retorna la lista de países para el frontend con estado activo/inactivo y sus términos completos."""
    if paises_activos is None or len(paises_activos) == 0:
        paises_activos = PAISES_POR_DEFECTO

    paises_set = set(p.strip().upper() for p in paises_activos)
    resultado = []
    for cod, info in DICCIONARIOS_PAISES.items():
        resultado.append({
            "id": cod,
            "codigo": cod,
            "nombre": info["nombre"],
            "bandera": info["bandera"],
            "descripcion": info["descripcion"],
            "total_terminos": len(info["terminos"]),
            "terminos": info["terminos"],
            "activo": cod in paises_set
        })
    return resultado
