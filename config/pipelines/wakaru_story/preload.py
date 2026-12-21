import json

from lib.services.servicemanager import ServiceManager
from lib.log.logger import Logger, OK

#Préchargement, avant la génération d'une histoire, du vocabulaire de Wakaru et des dernières histoires (API REST Sylo).
#  - Mots : TOUS les mots (pagination, Sylo plafonne "limit" à 200), car l'histoire ne doit utiliser qu'eux. Ils sont
#    écrits dans le prompt, groupés par nature, et gardés sous forme structurée pour la vérification (checkstory.py).
#  - Histoires : les plus récentes (titre et résumé), pour que le LLM évite un thème déjà traité.
#  - Type de thème : imposé à tour de rôle sur le nombre total d'histoires (sans état local à maintenir).
#Une erreur d'API lève une exception : échec du bloc, pas d'histoire générée sur des données incomplètes.
#
#Paramètres (clé "params" du bloc) :
#  - service       (str, défaut "wakaru") : nom du service Sylo.
#  - words_limit   (int, défaut 3000)     : nombre maximal de mots chargés.
#  - stories_limit (int, défaut 30)       : nombre d'histoires récentes chargées.
#  - words         (str) : clé du contexte où écrire la liste des mots (texte du prompt).
#  - words_data    (str) : clé du contexte où écrire les mots structurés [{writing, reading, pos}] (vérification).
#  - stories       (str) : clé du contexte où écrire les histoires récentes (texte du prompt).
#  - theme_types   (list[str], optionnel) : types de thème, imposés à tour de rôle.
#  - theme_type    (str, optionnel)       : clé du contexte où écrire le type de thème imposé.
PAGE_SIZE = 200
#Ordre et libellés des groupes de mots dans le prompt (les natures absentes vont dans "Autres")
POS_LABELS = {
    "noun": "Noms",
    "pronoun": "Pronoms",
    "demonstrative": "Démonstratifs",
    "verb_godan": "Verbes du groupe 1 (godan)",
    "verb_ichidan": "Verbes du groupe 2 (ichidan)",
    "verb_irregular": "Verbes irréguliers",
    "i_adjective": "Adjectifs en い",
    "na_adjective": "Adjectifs en な",
    "adverb": "Adverbes",
    "numeral": "Nombres",
    "counter": "Compteurs",
    "particle": "Particules",
    "copula": "Copule",
    "conjunction": "Conjonctions",
    "interjection": "Interjections et salutations",
    "expression": "Expressions",
    "prefix": "Préfixes",
    "suffix": "Suffixes",
}


def run(context, params):
    service = ServiceManager.get(params.get("service", "wakaru"))

    words = _words(service, int(params.get("words_limit", 3000)))
    stories, stories_total = _stories(service, int(params.get("stories_limit", 30)))

    context.set(params["words"], _formatWords(words) or "AUCUN")
    context.set(params["words_data"], [
        {"writing": w["writing"], "reading": w.get("reading") or "", "pos": (w.get("partofspeech") or {}).get("uid") or ""}
        for w in words
    ])
    context.set(params["stories"], "\n".join(_formatStory(s) for s in stories) or "AUCUNE")

    theme_types = params.get("theme_types") or []
    if theme_types and params.get("theme_type"):
        theme_type = theme_types[stories_total % len(theme_types)]
        context.set(params["theme_type"], theme_type)
        Logger.write(f"[Wakaru] Story preload : type de theme impose = {theme_type}", type=OK)

    Logger.write(f"[Wakaru] Story preload : {len(words)} word(s), {len(stories)} stor(ies) / {stories_total}", type=OK)
    return True


#Tous les mots, du plus ancien au plus récent, page par page
def _words(service, limit:int)->list:
    words, page = [], 1
    while len(words) < limit:
        batch = service.list("words", relations=["partofspeech"], order="id.ASC", limit=PAGE_SIZE, page=page) or []
        words.extend(w for w in batch if w.get("writing"))
        if len(batch) < PAGE_SIZE:
            break
        page += 1
    return words[:limit]


def _stories(service, limit:int)->tuple[list, int]:
    response = service.list("stories", order="id.DESC", limit=limit, with_meta=True) or {}
    items = response.get("data") or []
    total = (response.get("meta") or {}).get("total")
    return items, int(total) if total is not None else len(items)


#Un mot par ligne, groupés par nature : écriture(lecture) : traduction principale
def _formatWords(words:list)->str:
    groups = {}
    for w in words:
        pos = (w.get("partofspeech") or {}).get("uid") or ""
        groups.setdefault(pos if pos in POS_LABELS else "", []).append(w)
    blocks = []
    for pos in [*POS_LABELS, ""]:
        if groups.get(pos):
            lines = "\n".join(f"- {_word(w)}" for w in groups[pos])
            blocks.append(f"{POS_LABELS.get(pos, 'Autres')} :\n{lines}")
    return "\n\n".join(blocks)


def _word(w:dict)->str:
    writing, reading = w["writing"], w.get("reading") or ""
    text = writing if not reading or reading == writing else f"{writing}({reading})"
    translation = _translation(w.get("translations"))
    return f"{text} : {translation}" if translation else text


#"translations" est un tableau JSON sérialisé (ex : "[\"manger\"]") : on garde les deux premières traductions
def _translation(value)->str:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return value
    if isinstance(value, list):
        return ", ".join(str(v) for v in value[:2])
    return ""


def _formatStory(s:dict)->str:
    title, summary = s.get("title") or "(sans titre)", s.get("summary") or ""
    return f"- {title} : {summary}" if summary else f"- {title}"
