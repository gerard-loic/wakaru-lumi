import re
import html
import time
import httpx

from lib.log.logger import Logger, OK, WARNING

#Garantie d'une image de thème, sans LLM, après l'audit : si l'agent n'a pas renseigné theme.image (outil
#rechercher_images en erreur, aucun résultat retenu...), on la cherche ici avec ses mots-clés (theme.image_query).
#Sources, dans l'ordre : recherche Wikimedia Commons (avec nouveaux essais, sa recherche répond souvent
#"cirrussearch-too-busy-error" en HTTP 200), puis Openverse limité à la source Wikimedia (même fonds, sans CirrusSearch).
#Requêtes, dans l'ordre : image_query, ses deux premiers mots, puis la requête de dernier recours.
#theme.image_query est toujours retiré de la leçon : il ne sert qu'ici et n'est pas attendu par l'API Wakaru.
#Le bloc n'échoue jamais : sans image trouvée, la leçon part sans image (comportement précédent).
#
#Paramètres (clé "params" du bloc) :
#  - input    (str)           : clé du contexte de la leçon (structure validée), modifiée sur place.
#  - fallback (str, optionnel) : requête de dernier recours (défaut "Japan").
_COMMONS_URL = "https://commons.wikimedia.org/w/api.php"
_OPENVERSE_URL = "https://api.openverse.org/v1/images/"
#Même client que l'outil MCP rechercher_images de Lumi (politique User-Agent de Wikimedia)
_USER_AGENT = "Lumi/1.0 (https://e-kodo.fr)"
_TIMEOUT = 15
_DELAIS_ESSAIS = (0, 2, 5)
_ERREURS_PASSAGERES = {"cirrussearch-too-busy-error", "maxlag", "ratelimited"}
_LARGEUR_IMAGE = 1280
_LARGEUR_MIN = 800
_MIMES = {"image/jpeg", "image/png", "image/webp"}
_RE_HTML = re.compile(r"<[^>]+>")
_RE_ESPACES = re.compile(r"\s+")
_RE_COMMONS = re.compile(r"^(https://upload\.wikimedia\.org/wikipedia/commons)/([0-9a-f]/[0-9a-f]{2})/([^/?]+\.(?:jpe?g|png))$", re.IGNORECASE)


def run(context, params):
    lesson = context.resolve(params["input"])
    theme = lesson.get("theme") if isinstance(lesson, dict) else None
    if not isinstance(theme, dict):
        return True
    query = (theme.pop("image_query", None) or "").strip()

    if theme.get("image"):
        context.set(params["input"], lesson)
        return True

    queries = [q for q in dict.fromkeys([query, " ".join(query.split()[:2]), params.get("fallback", "Japan")]) if q]
    with httpx.Client(timeout=_TIMEOUT, headers={"User-Agent": _USER_AGENT}) as client:
        for q in queries:
            image = _search(client, q)
            if image:
                theme.update(image)
                Logger.write(f"[Wakaru] EnsureImage : image ajoutee pour {q!r} : {image['image']}", type=OK)
                break
        else:
            Logger.write(f"[Wakaru] EnsureImage : aucune image trouvee ({queries})", type=WARNING)

    context.set(params["input"], lesson)
    return True


def _search(client, query:str):
    for source in (_commons, _openverse):
        try:
            image = source(client, query)
            if image:
                return image
        except Exception as e:
            Logger.write(f"[Wakaru] EnsureImage : {source.__name__.strip('_')} en erreur pour {query!r} : {e}", type=WARNING)
    return None


def _commons(client, query:str):
    params = {
        "action": "query", "format": "json", "formatversion": 2,
        "generator": "search", "gsrsearch": f"{query} filetype:bitmap", "gsrnamespace": 6, "gsrlimit": 20,
        "prop": "imageinfo", "iiprop": "url|mime|size|extmetadata", "iiurlwidth": _LARGEUR_IMAGE,
        "iiextmetadatafilter": "LicenseShortName|Artist",
    }
    for delai in _DELAIS_ESSAIS:
        time.sleep(delai)
        response = client.get(_COMMONS_URL, params=params)
        response.raise_for_status()
        data = response.json()
        code = (data.get("error") or {}).get("code")
        if not code:
            break
        if code not in _ERREURS_PASSAGERES:
            raise RuntimeError(code)
    else:
        raise RuntimeError(f"{code} apres {len(_DELAIS_ESSAIS)} essais")

    for page in sorted(data.get("query", {}).get("pages", []), key=lambda p: p.get("index", 0)):
        info = (page.get("imageinfo") or [{}])[0]
        if info.get("mime") not in _MIMES or (info.get("width") or 0) < _LARGEUR_MIN:
            continue
        meta = info.get("extmetadata") or {}
        return _image(
            (info.get("thumburl") or info.get("url") or "").split("?")[0],
            meta.get("Artist", {}).get("value"),
            meta.get("LicenseShortName", {}).get("value"),
        )
    return None


def _openverse(client, query:str):
    response = client.get(_OPENVERSE_URL, params={"q": query, "source": "wikimedia", "extension": "jpg,jpeg,png,webp", "page_size": 20})
    response.raise_for_status()
    for r in response.json().get("results", []):
        if not r.get("url") or (r.get("width") or 0) < _LARGEUR_MIN:
            continue
        return _image(_thumb(r["url"], r.get("width") or 0), r.get("creator"), _licence(r.get("license"), r.get("license_version")))
    return None


def _image(url:str, author, licence):
    if not url:
        return None
    return {"image": url, "image_credit": _text(author, 100), "image_licence": _text(licence, 100)}


#Openverse donne l'original (souvent plusieurs Mo) : même vignette que la recherche Commons
def _thumb(url:str, width:int)->str:
    m = _RE_COMMONS.match(url)
    if not m or width <= _LARGEUR_IMAGE:
        return url
    return f"{m.group(1)}/thumb/{m.group(2)}/{m.group(3)}/{_LARGEUR_IMAGE}px-{m.group(3)}"


def _licence(code, version):
    if not code:
        return None
    if code == "pdm":
        return "Public domain"
    name = "CC0" if code == "cc0" else f"CC {code.upper()}"
    return f"{name} {version}" if version else name


#Les métadonnées Commons sont du HTML ; le schéma impose une chaîne non vide ou null
def _text(value, max_chars:int):
    if not value:
        return None
    text = _RE_ESPACES.sub(" ", html.unescape(_RE_HTML.sub(" ", str(value)))).strip()
    return text[:max_chars] or None
