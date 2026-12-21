import json
import re

from lib.log.logger import Logger, OK, WARNING

#Vérification, sans LLM, de l'histoire générée, avant son envoi à Wakaru (POST /stories).
#  1. Format : objet JSON avec "title", "summary", "japanese", "translation" (chaînes non vides) et "names" (facultatif).
#  2. Texte japonais : chaque groupe de mots (séparé par des espaces ou la ponctuation) doit se découper entièrement
#     en mots de la base (écriture ou lecture), sous leur forme de dictionnaire ou une forme conjuguée de niveau N5
#     (cf. _forms), ou en prénoms déclarés dans "names" (en kana uniquement). Tout reste est signalé comme mot inconnu,
#     avec les kanji absents de la base.
#  3. Alignement : une phrase par ligne, autant de lignes en japonais qu'en traduction, nombre de phrases borné.
#  4. Champs en français : aucun caractère japonais dans "title", "summary" et "translation".
#Le découpage est permissif (une suite de mots connus est acceptée même si le LLM l'a voulue comme un autre mot),
#mais il garantit qu'aucun kanji ni mot hors base ne passe.
#
#Paramètres (clé "params" du bloc) :
#  - input         (str)            : clé du contexte de la réponse du LLM (texte JSON).
#  - words_data    (str)            : clé du contexte des mots de la base (cf. preload.py).
#  - output        (str)            : clé du contexte où écrire le corps de POST /stories (si l'histoire est valide).
#  - issues        (str)            : clé du contexte où écrire la liste des problèmes (texte, "AUCUN" si aucun).
#  - min_sentences (int, défaut 5)  / max_sentences (int, défaut 12) : bornes du nombre de phrases.
#Renvoie False (branche on_error) si un problème est détecté.
FIELDS = ("title", "summary", "japanese", "translation")
MAX_NAMES = 3
JAPANESE_RE = re.compile(r"[぀-ヿ㐀-䶿一-鿿ｦ-ﾟ]")
KANJI_RE = re.compile(r"[㐀-䶿一-鿿々]")
KANA_RE = re.compile(r"^[ぁ-ゖァ-ヺー]+$")
#Séparateurs du texte japonais : espaces et ponctuation
SPLIT_RE = re.compile(r"[\s　。、，．,.！!？?「」『』（）()【】・…〜~：:；;\"'“”‘’]+")
_ESCAPE_RE = re.compile(r'\\(.)', re.DOTALL)
_VALID_ESCAPES = '"\\/bfnrtu'

POLITE = ("ます", "ません", "ました", "ませんでした", "ましょう")
#Godan : dernière syllabe -> (colonne i, colonne a, forme en て, forme en た)
GODAN = {
    "う": ("い", "わ", "って", "った"), "く": ("き", "か", "いて", "いた"), "ぐ": ("ぎ", "が", "いで", "いだ"),
    "す": ("し", "さ", "して", "した"), "つ": ("ち", "た", "って", "った"), "ぬ": ("に", "な", "んで", "んだ"),
    "ぶ": ("び", "ば", "んで", "んだ"), "む": ("み", "ま", "んで", "んだ"), "る": ("り", "ら", "って", "った"),
}
COPULA = ("です", "でした", "ではありません", "じゃありません", "ではありませんでした", "じゃありませんでした",
          "でしょう", "だ", "だった", "で")


def run(context, params):
    context.set(params["issues"], "AUCUN")
    issues = []

    story = _parse(context.resolve(params["input"]))
    if not isinstance(story, dict):
        return _fail(context, params, ["La réponse n'est pas un objet JSON valide : renvoie uniquement l'objet JSON demandé."])

    for field in FIELDS:
        if not isinstance(story.get(field), str) or not story[field].strip():
            issues.append(f"Le champ \"{field}\" est absent ou vide.")
    names = story.get("names") or []
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        issues.append("Le champ \"names\" doit être une liste de chaînes.")
        names = []
    if issues:
        return _fail(context, params, issues)

    names = [n.strip() for n in names if n.strip()]
    for name in names:
        if not KANA_RE.match(name):
            issues.append(f"Le prénom « {name} » doit être écrit uniquement en katakana (ou en hiragana).")
    if len(names) > MAX_NAMES:
        issues.append(f"Trop de prénoms ({len(names)}) : {MAX_NAMES} au maximum.")

    words = context.resolve(params["words_data"]) or []
    forms = _allForms(words) | {n for n in names if KANA_RE.match(n)}
    known_kanji = {c for w in words for c in KANJI_RE.findall(w["writing"])}

    japanese_lines = _lines(story["japanese"])
    translation_lines = _lines(story["translation"])
    for number, line in enumerate(japanese_lines, start=1):
        unknown = [chunk for chunk in SPLIT_RE.split(line) if chunk and not _segmentable(chunk, forms)]
        if unknown:
            issues.append(f"Ligne {number} « {line} » : mot(s) hors vocabulaire ou forme non autorisée : {'、'.join(unknown)}")
        missing_kanji = sorted({c for c in KANJI_RE.findall(line) if c not in known_kanji})
        if missing_kanji:
            issues.append(f"Ligne {number} : kanji absent(s) du vocabulaire : {'、'.join(missing_kanji)}")

    minimum, maximum = int(params.get("min_sentences", 5)), int(params.get("max_sentences", 12))
    if not minimum <= len(japanese_lines) <= maximum:
        issues.append(f"L'histoire compte {len(japanese_lines)} ligne(s) : il en faut entre {minimum} et {maximum} (une phrase par ligne).")
    if len(japanese_lines) != len(translation_lines):
        issues.append(f"\"japanese\" compte {len(japanese_lines)} ligne(s) et \"translation\" {len(translation_lines)} : "
                      "une ligne de traduction par ligne japonaise, dans le même ordre.")
    for field in ("title", "summary", "translation"):
        if JAPANESE_RE.search(story[field]):
            issues.append(f"Le champ \"{field}\" doit être entièrement en français, sans caractère japonais.")

    if issues:
        return _fail(context, params, issues)

    context.set(params["output"], {
        "title": story["title"].strip(),
        "summary": story["summary"].strip(),
        "japanese": "\n".join(japanese_lines),
        "translation": "\n".join(translation_lines),
    })
    Logger.write(f"[Wakaru] Story check : OK ({len(japanese_lines)} sentence(s)) : {story['title']}", type=OK)
    return True


def _fail(context, params, issues:list):
    context.set(params["issues"], "\n".join(f"- {i}" for i in issues))
    Logger.write(f"[Wakaru] Story check : {len(issues)} issue(s) : {' | '.join(issues)}", type=WARNING)
    return False


def _lines(text:str)->list:
    return [line.strip() for line in text.splitlines() if line.strip()]


#Tolère un texte ou un bloc markdown autour de l'objet, et les échappements invalides (ex. \')
def _parse(text):
    if isinstance(text, dict):
        return text
    if not isinstance(text, str):
        return None
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        return None
    text = text[start:end + 1]
    for candidate in (text, _ESCAPE_RE.sub(lambda m: m.group(0) if m.group(1) in _VALID_ESCAPES else m.group(1), text)):
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    return None


#Découpage du groupe en formes connues (programmation dynamique)
def _segmentable(chunk:str, forms:set)->bool:
    longest = max((len(f) for f in forms), default=0)
    reachable = [True] + [False] * len(chunk)
    for end in range(1, len(chunk) + 1):
        for start in range(max(0, end - longest), end):
            if reachable[start] and chunk[start:end] in forms:
                reachable[end] = True
                break
    return reachable[-1]


def _allForms(words:list)->set:
    forms = set()
    for w in words:
        for surface in {w["writing"], w.get("reading") or ""} - {""}:
            forms.update(_forms(surface, w.get("pos") or "", w.get("reading") or ""))
    return forms


#Formes autorisées d'un mot : forme de dictionnaire, et conjugaisons N5 selon sa nature
def _forms(surface:str, pos:str, reading:str)->set:
    forms = {surface}
    if pos == "verb_ichidan" and surface.endswith("る"):
        stem = surface[:-1]
        forms.update(stem + e for e in (*POLITE, "ない", "なかった", "た", "て", "たい"))
    elif pos == "verb_godan" and surface[-1] in GODAN:
        stem, (i, a, te, ta) = surface[:-1], GODAN[surface[-1]]
        if reading == "いく":
            te, ta = "って", "った"
        forms.update(stem + i + e for e in (*POLITE, "たい"))
        forms.update({stem + te, stem + ta})
        forms.update({"ない", "なかった"} if reading == "ある" else {stem + a + "ない", stem + a + "なかった"})
    elif pos == "verb_irregular":
        if surface.endswith("する"):
            stem = surface[:-2]
            forms.update(stem + e for e in [*("し" + p for p in POLITE), "しない", "しなかった", "した", "して", "したい"])
        elif surface.endswith(("くる", "来る")):
            stem = surface[:-2]
            kanji = surface.endswith("来る")
            ki, ko = ("来", "来") if kanji else ("き", "こ")
            forms.update(stem + e for e in [*(ki + p for p in POLITE), ko + "ない", ko + "なかった", ki + "た", ki + "て", ki + "たい"])
    elif pos == "i_adjective" and surface.endswith("い"):
        #いい se conjugue sur よい (よかった, よくない)
        stem = "よ" if surface == "いい" else surface[:-1]
        forms.update(stem + e for e in ("かった", "くない", "くなかった", "くて", "く"))
    elif pos == "na_adjective":
        forms.update({surface + "な", surface + "に"})
    elif pos == "copula" and surface == "です":
        forms.update(COPULA)
    return forms
