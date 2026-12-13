# Plan du 13/12/2026 — trois lots qui n'attendent pas les retours d'usage

Décidé avec Alexandre le 13/12/2026. Le projet reste en pause pour tout le
reste : le prochain vrai plan partira de l'observation d'une orthophoniste
rédigeant un bilan. Ces trois lots tiennent sans elle.

| Lot | Objet | Pourquoi maintenant |
|---|---|---|
| 1 | Diagnostic non dicté : écarté du compte-rendu, plus seulement signalé | Tous les modèles mesurés le 22/11 en écrivent parfois un ; un « Valider » trop rapide le laissait partir |
| 2 | Bilan de démonstration : un dossier fictif complet, créé à la demande | Voir le résultat en deux minutes, sans patient réel ni attente du modèle |
| 3 | Temps de rédaction : durée mesurée par bilan, affichée localement | Sans mesure, impossible de savoir si l'outil fait gagner du temps — le besoin n° 1 remonté |

Règles : un commit par lot ; `pytest`, `ruff check .` et les suites UI verts
avant chaque commit ; rien n'est poussé ni publié sans accord.

Hors périmètre (à décider après observation) : trames par type de bilan, bilan
de renouvellement comparé, retrait des exports Markdown/texte et du choix du
modèle dans la barre, attente de l'analyse, version macOS.
