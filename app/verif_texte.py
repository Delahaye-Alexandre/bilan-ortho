"""Adossement d'une rubrique proposée au matériau réellement dicté.

Constat de la revue du 2026-08-11 : soumise à « euh, bonjour, je ne sais pas
trop quoi dire, il fait beau aujourd'hui », l'anamnèse produite décrivait une
plainte clinique complète (évitement des situations de parole, souffrance
associée). Aucun signalement : `verif_chiffres` ne voit que les nombres, et une
prose entièrement inventée n'en contient pas.

La mesure ici est volontairement grossière — part des termes significatifs du
texte proposé qui se retrouvent dans le matériau source — et son seuil est bas.
Reformuler est le travail attendu de l'outil : une rédaction fidèle réemploie
une partie du vocabulaire dicté, jamais sa totalité. On ne cherche donc pas à
mesurer la fidélité, mais à repérer le cas franc : une rubrique substantielle
qui ne doit presque rien à ce qui a été dit. Mieux vaut manquer une invention
partielle que noyer le praticien d'alertes — ce sont les faux positifs qui
ruinent un garde-fou.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

from .verif_chiffres import _sans_accents

# Mots-outils : leur présence ne dit rien de l'origine du contenu.
_MOTS_OUTILS = {
    "avec", "sans", "dans", "pour", "vers", "chez", "cette", "celui", "leur",
    "leurs", "elle", "elles", "nous", "vous", "cela", "donc", "mais", "plus",
    "moins", "tres", "aussi", "meme", "entre", "apres", "avant", "lors",
    "lorsqu", "quand", "alors", "ainsi", "etre", "avoir", "fait", "faire",
    "peut", "doit", "sont", "etait", "ete", "cet", "ses", "son", "que", "qui",
}
# En deçà, une rubrique est trop courte pour qu'un recouvrement faible
# signifie quoi que ce soit (« Audition normale. »). Douze termes laissaient
# passer une plainte inventée de deux phrases (passe réelle du 2026-09-02).
LONGUEUR_MIN = 8
# Seuil délibérément bas : il ne doit se déclencher que sur le cas franc.
SEUIL = 0.2
# Le diagnostic et le projet thérapeutique sont, par nature, écrits dans le
# vocabulaire du clinicien plutôt que dans celui de la dictée (« trouble
# spécifique du langage écrit », « deux séances hebdomadaires ») : au seuil
# général, une conclusion parfaitement fondée était signalée une fois sur deux
# (passe réelle du 2026-09-02). Le garde-fou y reste, plus bas.
SEUIL_PAR_RUBRIQUE = {"diagnostic": 0.1, "projet": 0.1}
# Racine grossière : absorbe accords et flexions (« difficultés » /
# « difficulté », « langagières » / « langage »), sans lexique ni dépendance.
_RACINE = 6


def _termes(texte: str) -> list[str]:
    jetons = re.split(r"[^a-z0-9]+", _sans_accents(texte or "").lower())
    return [j for j in jetons if len(j) >= 4 and j not in _MOTS_OUTILS]


def adossement(propose: str, sources: Iterable[str]) -> float | None:
    """Part des termes du texte proposé retrouvés dans les sources.

    None quand le texte est trop court pour être jugé."""
    termes = _termes(propose)
    if len(termes) < LONGUEUR_MIN:
        return None
    connus = {t[:_RACINE] for s in sources for t in _termes(s or "")}
    retrouves = sum(1 for t in termes if t[:_RACINE] in connus)
    return retrouves / len(termes)


def seuil_pour(rubrique: str | None) -> float:
    """Seuil d'alerte applicable à une rubrique (clé de la trame)."""
    return SEUIL_PAR_RUBRIQUE.get(rubrique or "", SEUIL)


def signalements(
    propose: str, sources: Iterable[str], rubrique: str | None = None
) -> list[str]:
    """Message court prêt à afficher quand la rubrique n'est presque pas adossée."""
    part = adossement(propose, sources)
    if part is None or part >= seuil_pour(rubrique):
        return []
    return [
        f"rubrique très peu adossée à votre dictée ({round(part * 100)} % de ses "
        "termes s'y retrouvent) : vérifiez qu'elle n'affirme rien que vous "
        "n'ayez dit"
    ]



def redite(propose: str, existant: str) -> bool:
    """Le texte proposé répète-t-il, pour l'essentiel, ce que la rubrique
    contient déjà ? Jugé phrase par phrase, sur les phrases assez longues pour
    être signifiantes : une majorité de phrases déjà présentes (à la casse, aux
    accents, à la ponctuation et aux mots-outils près) signe une redite.

    La consigne « ne répète pas ce qui figure déjà » n'était garantie par rien :
    un second passage sur la même dictée réécrivait « Objet de la demande : … »
    à la suite du premier (passe réelle du 2026-09-05). On signale, on ne
    supprime pas — le praticien tranche."""
    corpus = " ".join(_termes(existant))
    phrases = [
        " ".join(_termes(p)) for p in re.split(r"[.!?\n]+", propose or "")
    ]
    candidates = [p for p in phrases if len(p.split()) >= 4]
    if not candidates or not corpus:
        return False
    deja = sum(1 for p in candidates if p in corpus)
    return deja / len(candidates) >= 0.6


def signalements_redite(propose: str, existant: str) -> list[str]:
    """Message court prêt à afficher quand la proposition redit la rubrique."""
    if not redite(propose, existant):
        return []
    return [
        "texte déjà présent pour l'essentiel dans la rubrique : vérifiez qu'il "
        "ne fait pas doublon"
    ]


# --- Diagnostic sans conclusion dictée ----------------------------------------
# Formules par lesquelles un clinicien énonce sa conclusion. Volontairement
# étroit sur les tournures (« avant de conclure » ou « je n'ai pas encore coté »
# n'en sont pas), large sur les noms de troubles : depuis que la proposition
# est écartée (et non plus seulement signalée), mieux vaut laisser passer un
# diagnostic dicté dans des mots inattendus que retenir celui de l'orthophoniste.
_CONCLUSION_DICTEE = re.compile(
    r"\b(je conclus|je conclue|nous concluons|en conclusion|ma conclusion|diagnostic|"
    r"je retiens|je pose|je propose le diagnostic|en faveur d|il s agit d un|"
    r"tableau de|evocateur d|compatible avec|troubles?|retard de|dys[a-z]{4,}|"
    r"begaiement|bredouillement|aphasie|apraxie|anarthrie|mutisme|surdite|"
    r"hypoacousie|deglutition atypique|presbyphagie|tdl|tsa|tdah)\b"
)


def signalement_diagnostic(propose: str, sources: Iterable[str]) -> list[str]:
    """Repère un diagnostic rédigé alors qu'aucune conclusion n'a été dictée.

    Mesuré le 2026-11-22 sur une dictée qui se terminait par « je propose de
    revoir Hugo dans trois semaines pour terminer le bilan avant de conclure » :
    le modèle par défaut a tout de même rempli la rubrique « Diagnostic » deux
    fois sur trois (« Hypophonémie avec simplification… », terme inventé), et
    les autres modèles essayés aussi. Le texte reprenant des mots de la dictée,
    le contrôle d'adossement ne voyait rien. Or c'est la seule rubrique que
    l'application s'interdit de rédiger d'elle-même : sans formule de
    conclusion dans ce qui a été dicté, la proposition est écartée du
    compte-rendu par l'appelant (cf. :func:`message_diagnostic_ecarte`).
    Une liste non vide vaut « à écarter »."""
    if not (propose or "").strip():
        return []
    dicte = _sans_accents(" ".join(s or "" for s in sources).lower()).replace("'", " ").replace("\u2019", " ")
    if _CONCLUSION_DICTEE.search(dicte):
        return []
    return ["aucune conclusion n'a été reconnue dans la dictée"]


def message_diagnostic_ecarte(texte: str) -> str:
    """Signalement porté par la rubrique « Diagnostic » quand la proposition du
    modèle a été écartée. Le texte écarté y figure : si la conclusion venait
    bien de l'orthophoniste, dans des mots que le contrôle n'a pas reconnus,
    elle se reprend d'ici — la dictée, elle, n'est plus à l'écran."""
    return (
        "aucune conclusion n'a été reconnue dans votre dictée, et l'application "
        "ne rédige pas de diagnostic à votre place : le passage suivant n'a pas "
        "été inscrit dans la rubrique. À reprendre seulement s'il vient de vous "
        f"— « {' '.join((texte or '').split())} »"
    )
