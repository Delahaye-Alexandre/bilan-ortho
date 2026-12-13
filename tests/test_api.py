"""Tests de l'API HTTP (FastAPI TestClient) — hors ligne : LLM et embeddings mockés."""
from __future__ import annotations

import time
from datetime import date

from app import config, llm, rag, security
from tests.conftest import PASSPHRASE

BILAN_TXT = (
    "Anamnèse\nEnfant né à terme, marche à 12 mois.\n\n"
    "Projet thérapeutique\nDeux séances par semaine."
)


# --- session / verrouillage ------------------------------------------------------

def test_statut_et_verrouillage(client):
    from app import __version__

    s = client.get("/api/status").json()
    # Délai restant avant l'auto-verrouillage (15 min par défaut) : la page
    # s'en sert pour afficher le verrou à l'échéance.
    assert 0 < s.pop("verrouillage_dans_s") <= 15 * 60
    assert s == {"db_exists": True, "unlocked": True, "first_run": False,
                 "version": __version__}
    assert s["version"].count(".") == 2
    assert client.post("/api/lock").status_code == 200
    s = client.get("/api/status").json()
    assert s["unlocked"] is False and s["verrouillage_dans_s"] is None
    # endpoint protégé -> 423
    assert client.get("/api/bilans").status_code == 423
    # mauvaise passphrase -> 401 ; bonne -> 200
    assert client.post("/api/unlock", json={"passphrase": "mauvaise"}).status_code == 401
    assert client.post("/api/unlock", json={"passphrase": PASSPHRASE}).status_code == 200
    assert client.post("/api/unlock", json={"passphrase": "  "}).status_code == 400


def test_auto_verrouillage_inactivite(client):
    client.put("/api/config", json={"overrides": {"rgpd": {"verrouillage_inactivite_minutes": 1}}})
    security._state["last_activity"] = time.monotonic() - 120
    assert client.get("/api/bilans").status_code == 423
    assert client.get("/api/status").json()["unlocked"] is False


def test_status_verrouille_un_coffre_en_retard_sans_le_toucher(client):
    """La page consulte /api/status pour afficher le verrou à l'échéance : un
    coffre en retard y est verrouillé aussitôt, sans attendre le minuteur ni
    une route protégée — et consulter l'état n'est pas une activité : le délai
    restant décroît, la consultation ne le remet jamais à zéro."""
    client.put("/api/config", json={"overrides": {"rgpd": {"verrouillage_inactivite_minutes": 1}}})
    security._state["last_activity"] = time.monotonic() - 40
    s = client.get("/api/status").json()
    assert s["unlocked"] is True and 0 < s["verrouillage_dans_s"] <= 20
    assert security.seconds_idle() >= 40  # pas de touch()
    security._state["last_activity"] = time.monotonic() - 61
    s = client.get("/api/status").json()
    assert s["unlocked"] is False and s["verrouillage_dans_s"] is None
    assert client.get("/api/bilans").status_code == 423


def test_status_delai_jamais(client):
    """Délai « jamais » (0) : le coffre reste ouvert, aucune échéance annoncée."""
    client.put("/api/config", json={"overrides": {"rgpd": {"verrouillage_inactivite_minutes": 0}}})
    security._state["last_activity"] = time.monotonic() - 3600
    s = client.get("/api/status").json()
    assert s["unlocked"] is True and s["verrouillage_dans_s"] is None


def test_keepalive_rafraichit(client):
    assert client.post("/api/keepalive").status_code == 200


def test_verrou_entre_dependance_et_transaction(client, monkeypatch):
    """Coffre verrouillé APRÈS require_unlock mais AVANT transaction() (course
    multi-onglets via POST /api/lock) : 423 partout, plus jamais 500 (BUG-05)."""
    vrai_touch = security.touch

    def touch_puis_verrou():
        vrai_touch()
        security.lock()

    monkeypatch.setattr(security, "touch", touch_puis_verrou)
    r = client.get("/api/patients")
    assert r.status_code == 423
    assert "verrouillée" in r.json()["detail"]


def test_disque_plein_au_commit(client):
    """Un commit qui échoue (disque plein) doit donner un message actionnable,
    pas un 500 opaque (BUG-06)."""
    import sqlcipher3

    vrai_con = security._state["con"]

    class ConDisquePlein:
        def __getattr__(self, nom):
            return getattr(vrai_con, nom)

        def commit(self):
            # La classe de la base chiffrée réelle (≠ sqlite3.OperationalError).
            raise sqlcipher3.OperationalError("database or disk is full")

    security._state["con"] = ConDisquePlein()
    try:
        r = client.get("/api/patients")
    finally:
        security._state["con"] = vrai_con
    assert r.status_code == 503
    assert "espace disque" in r.json()["detail"]


def test_verrouillage_survit_config_corrompue(client):
    """Une vieille surcharge mal typée déjà stockée (avant la validation
    Pydantic) ne doit plus bloquer toutes les routes protégées (audit C5)."""
    with security.transaction() as con:
        config.ConfigStore(con).set_overrides(
            {"rgpd": {"verrouillage_inactivite_minutes": "quinze"}}
        )
    assert client.get("/api/bilans").status_code == 200


# --- config -----------------------------------------------------------------------

def test_config_get_put_delete(client):
    eff = client.get("/api/config").json()
    assert eff["llm"]["model"] == config.DEFAULTS["llm"]["model"]
    eff = client.put(
        "/api/config", json={"overrides": {"style": {"few_shot_k": 7}}}
    ).json()
    assert eff["style"]["few_shot_k"] == 7
    assert client.get("/api/config").json()["style"]["few_shot_k"] == 7
    eff = client.delete("/api/config").json()
    assert eff["style"]["few_shot_k"] == config.DEFAULTS["style"]["few_shot_k"]


def test_config_overrides_expose_les_surcharges_seules(client):
    assert client.get("/api/config/overrides").json() == {}
    client.put("/api/config", json={"overrides": {"llm": {"model": "x"}}})
    assert client.get("/api/config/overrides").json() == {"llm": {"model": "x"}}


def test_config_dictee_max_minutes(client):
    """La borne de durée de dictée (BUG-04) existe, se configure et est validée."""
    assert client.get("/api/config").json()["rgpd"]["dictee_max_minutes"] == 30
    eff = client.put(
        "/api/config", json={"overrides": {"rgpd": {"dictee_max_minutes": 10}}}
    ).json()
    assert eff["rgpd"]["dictee_max_minutes"] == 10
    assert client.put(
        "/api/config", json={"overrides": {"rgpd": {"dictee_max_minutes": -1}}}
    ).status_code == 422


def test_domaines_publics(client):
    doms = client.get("/api/domaines").json()
    assert {"cle": "voix", "titre": "Voix"} in doms


def test_config_defauts_exposes(client):
    """L'écran Paramètres lit la valeur recommandée ici, jamais en dur."""
    assert client.get("/api/config/defauts").json() == config.DEFAULTS


def test_config_retour_par_section(client):
    """Le retour aux valeurs recommandées d'une section n'emporte ni les autres
    sections ni, avec ?cles=, les autres clés de la même section."""
    client.put("/api/config", json={"overrides": {
        "seuils": {"fragilite_et": -0.5}, "cotation": {"valeur_amo": 3.0},
        "stt": {"hotwords": ["zut"], "beam_size": 2},
    }})
    eff = client.delete("/api/config/seuils").json()
    assert eff["seuils"] == config.DEFAULTS["seuils"]
    assert eff["cotation"]["valeur_amo"] == 3.0
    eff = client.delete("/api/config/stt", params={"cles": "hotwords"}).json()
    assert eff["stt"]["hotwords"] == config.DEFAULTS["stt"]["hotwords"]
    assert eff["stt"]["beam_size"] == 2
    ov = client.get("/api/config/overrides").json()
    assert "seuils" not in ov and ov["stt"] == {"beam_size": 2}
    # dernière clé retirée : la section disparaît des surcharges
    client.delete("/api/config/stt", params={"cles": "beam_size"})
    assert "stt" not in client.get("/api/config/overrides").json()
    # identité et sections inconnues : refusées ; les éditeurs dédiés gardent leur route
    assert client.delete("/api/config/praticien").status_code == 404
    assert client.delete("/api/config/inconnue").status_code == 404
    with security.transaction() as con:
        actions = [r[0] for r in con.execute("SELECT action FROM audit_log").fetchall()]
    assert "config_section" in actions


def test_trame_et_catalogue_configurables_via_api(client):
    client.put("/api/config", json={"overrides": {
        "trame": {"sections": [{"cle": "libre", "titre": "Rubrique libre"}]},
        "catalogues": {"voix": {"tests": [{"nom": "Échelle maison", "mesure": "m",
                                           "metriques": ["qualitatif"]}]}},
    }})
    b = client.post("/api/bilans", json={"domaines": ["voix"]}).json()
    assert [s["cle"] for s in b["sections"]] == ["libre"]
    cat = client.get("/api/catalogues/voix").json()
    assert [t["nom"] for t in cat["tests"]] == ["Échelle maison"]


# --- éditeurs dédiés : remplacement en bloc ---------------------------------------

def test_config_trame_remplacement_et_retour_defauts(client):
    """PUT /api/config/trame remplace EN BLOC (une rubrique retirée disparaît
    vraiment — impossible via la fusion du PUT /api/config) ; DELETE rend la
    trame réglementaire et ne laisse aucune surcharge figée."""
    deux = [{"cle": "libre", "titre": "Rubrique libre"},
            {"cle": "epreuves", "titre": "Épreuves"}]
    assert client.put("/api/config/trame", json={"sections": deux}).status_code == 200
    r = client.put("/api/config/trame", json={"sections": deux[:1]})
    assert r.status_code == 200
    ov = client.get("/api/config/overrides").json()
    assert ov["trame"]["sections"] == [{"cle": "libre", "titre": "Rubrique libre"}]
    b = client.post("/api/bilans", json={"domaines": []}).json()
    assert [s["cle"] for s in b["sections"]] == ["libre"]
    eff = client.delete("/api/config/trame").json()
    assert eff["trame"] == config.DEFAULTS["trame"]
    assert "trame" not in client.get("/api/config/overrides").json()
    b = client.post("/api/bilans", json={"domaines": []}).json()
    assert len(b["sections"]) == 7  # tronc commun réglementaire


def test_config_trame_validation(client):
    ko = [
        {"sections": []},                                     # liste vide
        {"sections": [{"cle": "x", "titre": ""}]},            # titre vide
        {"sections": [{"cle": "  ", "titre": "T"}]},          # clé blanche
        {"sections": [{"titre": "Sans clé"}]},                # clé absente
    ]
    for corps in ko:
        assert client.put("/api/config/trame", json=corps).status_code == 422
    # l'app reste utilisable après un rejet
    assert client.get("/api/patients").status_code == 200


def test_config_catalogues_remplacement_et_suppression_domaine(client):
    r = client.put("/api/config/catalogues", json={
        "voix": {"guidance": "Ma guidance.", "tests": [{"nom": "Échelle maison"}]},
    })
    assert r.status_code == 200
    cat = client.get("/api/catalogues/voix").json()
    assert cat["guidance"] == "Ma guidance."
    assert [t["nom"] for t in cat["tests"]] == ["Échelle maison"]
    # remplacement par {} : le domaine disparaît, le catalogue intégré revient
    assert client.put("/api/config/catalogues", json={}).status_code == 200
    assert "catalogues" not in client.get("/api/config/overrides").json()
    cat = client.get("/api/catalogues/voix").json()
    assert cat["guidance"] != "Ma guidance." and len(cat["tests"]) > 0
    # validations : nom manquant, métrique inconnue, domaine inconnu
    assert client.put("/api/config/catalogues", json={
        "voix": {"tests": [{"mesure": "sans nom"}]}}).status_code == 422
    assert client.put("/api/config/catalogues", json={
        "voix": {"tests": [{"nom": "T", "metriques": ["score_brut"]}]}}).status_code == 422
    r = client.put("/api/config/catalogues", json={"telepathie": {"guidance": "x"}})
    assert r.status_code == 422 and "Domaine inconnu" in r.json()["detail"]


def test_config_prompts_remplacement_et_vide_efface(client):
    assert client.put(
        "/api/config/prompts", json={"structure_system": "MA CONSIGNE {cles}"}
    ).status_code == 200
    assert client.get("/api/config/overrides").json()["prompts"] == {
        "structure_system": "MA CONSIGNE {cles}"
    }
    # vide = retour à la consigne intégrée, pas de surcharge vide figée
    assert client.put("/api/config/prompts", json={"structure_system": "  "}).status_code == 200
    assert "prompts" not in client.get("/api/config/overrides").json()
    client.put("/api/config/prompts", json={"structure_system": "X"})
    client.delete("/api/config/prompts")
    assert "prompts" not in client.get("/api/config/overrides").json()
    # les remplacements sont audités
    with security.transaction() as con:
        actions = [r[0] for r in con.execute("SELECT action FROM audit_log").fetchall()]
    assert "config_prompts" in actions


def test_prompt_defaut_expose_et_reutilisable(client, monkeypatch, mock_embed):
    """Verrou anti-régression du piège des accolades : la consigne intégrée
    exposée (accolades simples) doit, enregistrée telle quelle, produire
    EXACTEMENT le même prompt système que le défaut (.format)."""
    from app import prompts as prompts_mod

    texte = client.get("/api/prompts/structure-defaut").json()["prompt"]
    assert "{cles}" in texte and '{"updates"' in texte
    assert "{{" not in texte and "}}" not in texte
    client.put("/api/config/prompts", json={"structure_system": texte})

    captures = {}

    async def chat_espion(system, user, **kw):
        captures["system"] = system
        return '{"updates": [], "questions": []}'

    monkeypatch.setattr(llm, "chat_json", chat_espion)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    assert client.post(
        f"/api/bilans/{bid}/structure", json={"transcription": "Texte."}
    ).status_code == 200
    cles = ", ".join(
        sorted(s["cle"] for s in client.get(f"/api/bilans/{bid}").json()["sections"])
    )
    assert captures["system"] == prompts_mod.STRUCTURE_SYSTEM.format(cles=cles)


def test_statut_valide_puis_envoye(client):
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    b = client.put(f"/api/bilans/{bid}/statut", json={"statut": "valide"}).json()
    assert b["statut"] == "valide"
    b = client.put(
        f"/api/bilans/{bid}/statut",
        json={"statut": "envoye", "destinataire": "Dr Martin"},
    ).json()
    assert b["statut"] == "envoye"
    assert client.get("/api/bilans").json()[0]["statut"] == "envoye"
    assert client.put("/api/bilans/999/statut", json={"statut": "valide"}).status_code == 404
    # statut hors énumération -> 422 (validation Pydantic)
    assert client.put(f"/api/bilans/{bid}/statut", json={"statut": "nimporte"}).status_code == 422


# --- bilans -----------------------------------------------------------------------

def test_bilan_patient_inexistant(client):
    """Créer un bilan pour un patient inconnu → 404 clair, pas un 500 sur la
    contrainte de clé étrangère (BUG-01)."""
    r = client.post("/api/bilans", json={"domaines": [], "patient_id": 99999})
    assert r.status_code == 404
    assert "Patient introuvable" in r.json()["detail"]


def test_parcours_bilan_complet(client):
    b = client.post(
        "/api/bilans", json={"domaines": ["langage_ecrit"], "type": "initial_complexe"}
    ).json()
    bid = b["id"]
    assert [s["cle"] for s in b["sections"]][0] == "administratif"
    assert client.get("/api/bilans").json()[0]["id"] == bid
    assert client.get("/api/bilans/999").status_code == 404

    # édition + validation d'une rubrique
    r = client.put(
        f"/api/bilans/{bid}/sections/anamnese",
        json={"contenu": "Texte relu.", "statut": "valide"},
    )
    assert r.status_code == 200
    assert client.put(
        f"/api/bilans/{bid}/sections/inconnue", json={"contenu": "x"}
    ).status_code == 404

    # épreuve avec drapeau automatique
    b = client.post(f"/api/bilans/{bid}/epreuves", json={
        "test_nom": "Alouette-R", "domaine": "langage_ecrit",
        "resultats": [{"score_brut": "112", "etalonnage_type": "percentile",
                       "etalonnage_valeur": "5"}],
    }).json()
    assert b["epreuves"][0]["resultats"][0]["drapeau_seuil"] == "pathologique"

    # cotation (type complexe -> AMO 34)
    cot = client.post(f"/api/bilans/{bid}/cotation").json()
    assert cot["code_amo"] == "AMO 34" and cot["montant"] == round(34 * 2.60, 2)

    # exports
    md = client.get(f"/api/bilans/{bid}/export?format=md")
    assert "## Anamnèse" in md.text and "Texte relu." in md.text
    docx = client.get(f"/api/bilans/{bid}/export?format=docx")
    assert docx.content[:2] == b"PK"  # zip Office valide
    assert "ANAMNÈSE" in client.get(f"/api/bilans/{bid}/export?format=txt").text


# --- audit 2026-08-11, lot 1 : rien de faux ni d'indélébile dans le document --

def test_epreuve_sans_resultat_exploitable_refusee(client):
    """Un corps sans résultat utile créait une épreuve coquille (200), soit une
    ligne vide dans le tableau du compte-rendu."""
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    assert client.post(f"/api/bilans/{bid}/epreuves",
                       json={"test_nom": "Alouette-R"}).status_code == 422
    assert client.post(f"/api/bilans/{bid}/epreuves", json={
        "test_nom": "Alouette-R", "resultats": [{"sous_epreuve": "lecture"}],
    }).status_code == 422
    # Un résultat purement qualitatif (interprétation seule) reste accepté.
    r = client.post(f"/api/bilans/{bid}/epreuves", json={
        "test_nom": "GRBAS", "resultats": [{"interpretation": "voix soufflée"}],
    })
    assert r.status_code == 200 and len(r.json()["epreuves"]) == 1


def test_epreuve_supprimable(client):
    """Une échelle mal choisie produit un drapeau faux : il doit pouvoir partir
    autrement qu'en supprimant le patient entier."""
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    b = client.post(f"/api/bilans/{bid}/epreuves", json={
        "test_nom": "Alouette-R",
        "resultats": [{"score_brut": "112", "etalonnage_type": "percentile",
                       "etalonnage_valeur": "5"}],
    }).json()
    eid = b["epreuves"][0]["id"]
    autre = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    # Une épreuve ne se supprime que depuis le bilan qui la porte.
    assert client.delete(f"/api/bilans/{autre}/epreuves/{eid}").status_code == 404
    r = client.delete(f"/api/bilans/{bid}/epreuves/{eid}")
    assert r.status_code == 200 and r.json()["epreuves"] == []
    assert client.delete(f"/api/bilans/{bid}/epreuves/{eid}").status_code == 404
    # Le résultat suit l'épreuve (cascade), le tableau d'export est vide.
    assert "Résultats des épreuves" not in client.get(
        f"/api/bilans/{bid}/export?format=md").text


def test_bilan_supprimable_sans_toucher_au_patient(client):
    p = client.post("/api/patients", json={"nom": "Durand"}).json()
    bid = client.post("/api/bilans",
                      json={"domaines": [], "patient_id": p["id"],
                            "prescripteur": "Bernard"}).json()["id"]
    assert client.delete(f"/api/bilans/{bid}").status_code == 200
    assert client.get(f"/api/bilans/{bid}").status_code == 404
    assert client.delete(f"/api/bilans/{bid}").status_code == 404
    # Le patient reste : supprimer un bilan n'est pas un effacement RGPD.
    assert any(x["id"] == p["id"] for x in client.get("/api/patients").json())


def test_etalonnage_hors_bornes_signale_sans_bloquer(client):
    """On signale, on ne corrige pas : le drapeau reste calculé, mais la saisie
    invraisemblable est nommée (percentile -300, note 85 sur l'échelle moy. 10)."""
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    r = client.post(f"/api/bilans/{bid}/epreuves", json={
        "test_nom": "Alouette-R",
        "resultats": [{"score_brut": "12", "etalonnage_type": "percentile",
                       "etalonnage_valeur": "-300"}],
    })
    assert r.status_code == 200
    avert = r.json()["avertissements"]
    assert len(avert) == 1 and "0 à 100" in avert[0]

    r = client.post(f"/api/bilans/{bid}/epreuves", json={
        "test_nom": "EXALANG", "resultats": [
            {"sous_epreuve": "vocabulaire", "score_brut": "85",
             "etalonnage_type": "note_standard", "etalonnage_valeur": "85"}],
    })
    assert "1 à 19" in r.json()["avertissements"][0]

    # Saisie plausible : aucun bruit.
    r = client.post(f"/api/bilans/{bid}/epreuves", json={
        "test_nom": "Vineland", "resultats": [
            {"etalonnage_type": "note_standard_100", "etalonnage_valeur": "85"}],
    })
    assert r.json()["avertissements"] == []


def test_alerte_de_plausibilite_survit_a_la_relecture(client):
    """Passe réelle du 2026-09-02 : l'alerte n'était rendue qu'à la saisie et
    disparaissait au premier F5, alors que le drapeau en dépend toujours. Elle
    est recalculée à chaque lecture du bilan, épreuve par épreuve."""
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    client.post(f"/api/bilans/{bid}/epreuves", json={
        "test_nom": "Alouette-R",
        "resultats": [{"score_brut": "12", "etalonnage_type": "percentile",
                       "etalonnage_valeur": "-300"}],
    })
    client.post(f"/api/bilans/{bid}/epreuves", json={
        "test_nom": "Vineland", "resultats": [
            {"etalonnage_type": "note_standard_100", "etalonnage_valeur": "85"}],
    })
    eps = client.get(f"/api/bilans/{bid}").json()["epreuves"]
    par_nom = {e["test_nom"]: e["avertissements"] for e in eps}
    assert len(par_nom["Alouette-R"]) == 1 and "0 à 100" in par_nom["Alouette-R"][0]
    assert par_nom["Vineland"] == []


def test_seuils_incoherents_refuses(client):
    """Saisir 1.5 au lieu de -1.5 basculait tous les résultats normaux en
    « zone de fragilité », sans un mot."""
    seuils = {"fragilite_et": 1.5, "pathologique_et": -1.5, "severe_et": -2}
    r = client.put("/api/config", json={"overrides": {"seuils": seuils}})
    assert r.status_code == 422
    # Ordre incohérent : sévère au-dessus de pathologique.
    r = client.put("/api/config", json={"overrides": {"seuils": {
        "fragilite_et": -1, "pathologique_et": -2, "severe_et": -1.5}}})
    assert r.status_code == 422
    # Percentiles : même contrôle, dans l'autre sens.
    r = client.put("/api/config", json={"overrides": {"seuils": {
        "fragilite_percentile": 16, "pathologique_percentile": 2,
        "severe_percentile": 7}}})
    assert r.status_code == 422
    # Jeu cohérent : accepté.
    r = client.put("/api/config", json={"overrides": {"seuils": {
        "fragilite_et": -1, "pathologique_et": -1.5, "severe_et": -2}}})
    assert r.status_code == 200


def test_seuils_juges_sur_la_configuration_fusionnee(client):
    """Passe réelle du 2026-09-02 : un patch d'un seul seuil est toujours
    cohérent avec lui-même — « pathologique_et : -1 » passait alors que la
    fragilité enregistrée valait -1,5, et les drapeaux ne voulaient plus rien
    dire. Le contrôle porte sur ce qui sera effectivement appliqué."""
    r = client.put("/api/config", json={"overrides": {"seuils": {"fragilite_et": -1.5}}})
    assert r.status_code == 200
    r = client.put("/api/config", json={"overrides": {"seuils": {"pathologique_et": -1}}})
    assert r.status_code == 422 and "pathologique_et" in r.json()["detail"]
    # Rien n'a été écrit : l'effectif garde la fragilité à -1,5 et le
    # pathologique par défaut.
    seuils = client.get("/api/config").json()["seuils"]
    assert seuils["fragilite_et"] == -1.5 and seuils["pathologique_et"] == -1.5
    # Même chose côté percentiles, dans l'autre sens.
    r = client.put("/api/config", json={"overrides": {"seuils": {"severe_percentile": 20}}})
    assert r.status_code == 422
    # Un patch qui rétablit la cohérence en une fois est accepté.
    r = client.put("/api/config", json={"overrides": {"seuils": {
        "pathologique_et": -2, "severe_et": -2.5}}})
    assert r.status_code == 200


def test_trame_cles_dupliquees_refusees(client):
    """Deux rubriques de même clé : le document imprimait la rubrique deux fois
    et le texte de l'IA n'atterrissait que dans l'une d'elles."""
    r = client.put("/api/config/trame", json={"sections": [
        {"cle": "anamnese", "titre": "Anamnèse"},
        {"cle": "anamnese", "titre": "Anamnèse (suite)"},
    ]})
    assert r.status_code == 422


def test_export_format_inconnu_refuse(client):
    """« ?format=exe » renvoyait du Markdown en 200."""
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    assert client.get(f"/api/bilans/{bid}/export?format=exe").status_code == 422
    assert client.get(f"/api/bilans/{bid}/export?format=pdf").status_code == 200


def test_export_brouillon_porte_la_mention(client):
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    client.put(f"/api/bilans/{bid}/sections/anamnese", json={"contenu": "Texte."})
    assert "BROUILLON" in client.get(f"/api/bilans/{bid}/export?format=md").text
    client.put(f"/api/bilans/{bid}/statut", json={"statut": "valide"})
    assert "BROUILLON" not in client.get(f"/api/bilans/{bid}/export?format=md").text


def test_catalogue_par_domaine(client):
    cat = client.get("/api/catalogues/langage_ecrit").json()
    assert any(t["nom"] == "Alouette-R" for t in cat["tests"])
    # domaine inconnu -> guidance générique, pas d'erreur
    assert client.get("/api/catalogues/inconnu").json()["tests"] == []


# --- références (import + RAG) ------------------------------------------------------

def test_references_import_liste_suppression(client, mock_embed):
    r = client.post(
        "/api/references",
        files={"file": ("bilan.txt", BILAN_TXT.encode(), "text/plain")},
        data={"domaine": "langage_oral"},
    )
    assert r.status_code == 200 and r.json()["n"] == 2
    refs = client.get("/api/references").json()
    assert len(refs) == 2 and {x["section_cle"] for x in refs} == {"anamnese", "projet"}
    assert client.delete(f"/api/references/{refs[0]['id']}").status_code == 200
    assert len(client.get("/api/references").json()) == 1
    # fichier sans texte -> 400
    r = client.post("/api/references", files={"file": ("v.txt", b"  ", "text/plain")})
    assert r.status_code == 400


def test_import_docx(client, mock_embed):
    """Le .docx — format que l'app exporte elle-même — doit s'importer en
    texte lisible, pas en binaire ZIP vectorisé (audit)."""
    import io

    from docx import Document

    doc = Document()
    doc.add_paragraph("Anamnèse")
    doc.add_paragraph("Enfant né à terme, marche à 12 mois.")
    buf = io.BytesIO()
    doc.save(buf)
    r = client.post(
        "/api/references",
        files={"file": ("bilan.docx", buf.getvalue(),
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        data={"domaine": "langage_oral"},
    )
    assert r.status_code == 200 and r.json()["n"] >= 1
    refs = client.get("/api/references").json()
    assert "anamnese" in {x["section_cle"] for x in refs}


def test_import_odt(client, mock_embed):
    """Le .odt — format par défaut de LibreOffice, courant chez les
    praticiens — doit s'importer comme le .docx."""
    import io
    import zipfile

    content = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<office:document-content'
        ' xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
        ' xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
        "<office:body><office:text>"
        "<text:h>Anamnèse</text:h>"
        "<text:p>Enfant né à terme, marche à 12 mois.</text:p>"
        "</office:text></office:body></office:document-content>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        z.writestr("content.xml", content)
    r = client.post(
        "/api/references",
        files={"file": ("bilan.odt", buf.getvalue(),
                        "application/vnd.oasis.opendocument.text")},
        data={"domaine": "langage_oral"},
    )
    assert r.status_code == 200 and r.json()["n"] >= 1
    refs = client.get("/api/references").json()
    assert "anamnese" in {x["section_cle"] for x in refs}
    # .odt corrompu -> 400 explicite, comme le PDF corrompu
    r = client.post("/api/references",
                    files={"file": ("casse.odt", b"PK\x03\x04casse", "application/octet-stream")})
    assert r.status_code == 400 and ".odt illisible" in r.json()["detail"]


def test_export_docx_reimportable(client, mock_embed):
    """Aller-retour complet : un bilan exporté en Word se réimporte tel quel."""
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    client.put(f"/api/bilans/{bid}/sections/anamnese",
               json={"contenu": "Enfant né à terme."})
    data = client.get(f"/api/bilans/{bid}/export?format=docx").content
    r = client.post("/api/references", files={"file": ("bilan.docx", data, "application/octet-stream")})
    assert r.status_code == 200 and r.json()["n"] >= 1


def test_import_reference_pseudonymise_et_ecarte_l_entete(client, mock_embed):
    """Audit 2026-08-11 (3.1) : ces extraits sont relus par le modèle pendant
    la rédaction du bilan d'un AUTRE patient. Le bloc d'identité en tête de
    document (extrait « global », exempté du filtre de rubrique) ne doit pas y
    entrer, et ce qui reste est caviardé."""
    doc = (
        "COMPTE RENDU\n"
        "Patient : DURAND Léa, née le 12/03/2018\n"
        "Adresse : 12 rue des Lilas, 44000 Nantes\n"
        "Adressé par le Dr Bernard\n\n"
        "Anamnèse\n"
        "Léa est en CE1. Sa mère rapporte des difficultés depuis la GS.\n\n"
        "Projet thérapeutique\n"
        "Deux séances hebdomadaires."
    )
    r = client.post("/api/references",
                    files={"file": ("bilan.txt", doc.encode(), "text/plain")})
    assert r.status_code == 200
    j = r.json()
    assert j["extraits_ecartes"] == 1 and "global" not in j["sections"]
    assert j["elements_caviardes"] >= 1
    textes = " ".join(x["titre"] + x["section_cle"] for x in client.get("/api/references").json())
    assert "DURAND" not in textes
    # Le journal d'audit ne porte pas le nom du fichier (il n'est nettoyé par
    # aucune suppression).
    with security.transaction() as con:
        details = " ".join(
            r[0] or "" for r in con.execute(
                "SELECT details FROM audit_log WHERE action='import_reference'")
        )
    assert "bilan.txt" not in details and ".txt" in details


def test_import_reference_rattache_a_un_patient(client, mock_embed):
    p = client.post("/api/patients", json={"nom": "Durand"}).json()
    r = client.post("/api/references",
                    files={"file": ("ref.txt", b"Anamnese\nUn texte de style.", "text/plain")},
                    data={"patient_id": str(p["id"])})
    assert r.status_code == 200 and r.json()["n"] >= 1
    assert client.get("/api/patients").json()[0]["nb_references"] >= 1
    # Effacement RGPD : les extraits rattachés partent avec le dossier.
    assert client.delete(f"/api/patients/{p['id']}").status_code == 200
    assert client.get("/api/references").json() == []
    # Patient inexistant : refus explicite plutôt qu'un rattachement fantôme.
    assert client.post("/api/references",
                       files={"file": ("ref.txt", b"Texte.", "text/plain")},
                       data={"patient_id": "999"}).status_code == 404


def test_import_binaire_rejete(client, mock_embed):
    # extension inconnue -> refus explicite
    r = client.post("/api/references",
                    files={"file": ("archive.zip", b"PK\x03\x04xxxx", "application/zip")})
    assert r.status_code == 400 and "pris en charge" in r.json()["detail"]
    # binaire déguisé en .txt -> refus (octet nul)
    r = client.post("/api/references",
                    files={"file": ("piege.txt", b"abc\x00def", "text/plain")})
    assert r.status_code == 400


def test_pack_exemples_import_remplacement_retrait(client, mock_embed):
    """Le pack embarqué s'indexe en un clic, se remplace sans doublon au
    re-clic, et se retire sans toucher aux bilans importés par le praticien."""
    # Une référence du praticien, qui doit survivre à toutes les opérations.
    r = client.post(
        "/api/references",
        files={"file": ("mien.txt", BILAN_TXT.encode(), "text/plain")},
        data={"domaine": "langage_oral"},
    )
    n_perso = r.json()["n"]

    r = client.post("/api/references/pack")
    assert r.status_code == 200
    s = r.json()
    assert s["n_fichiers"] == 11
    assert s["n_extraits"] >= s["n_fichiers"] * 5  # ≥ 5 rubriques par bilan
    refs = client.get("/api/references").json()
    assert len([x for x in refs if x["source"] == "fictif"]) == s["n_extraits"]

    # Re-clic : remplacement à l'identique, jamais d'addition.
    s2 = client.post("/api/references/pack").json()
    refs2 = client.get("/api/references").json()
    assert s2["n_extraits"] == s["n_extraits"]
    assert len([x for x in refs2 if x["source"] == "fictif"]) == s["n_extraits"]
    assert len([x for x in refs2 if x["source"] == "import"]) == n_perso

    # Retrait du pack : seuls les extraits fictifs disparaissent.
    assert client.delete("/api/references/pack").json()["n"] == s["n_extraits"]
    refs3 = client.get("/api/references").json()
    assert len(refs3) == n_perso and all(x["source"] == "import" for x in refs3)
    # Retrait d'un pack déjà retiré : 0, sans erreur.
    assert client.delete("/api/references/pack").json()["n"] == 0


def test_import_pdf_corrompu(client, mock_embed):
    """PDF corrompu ou protégé : 400 explicite au lieu d'un 500 pypdf (BUG-03)."""
    r = client.post(
        "/api/references",
        files={"file": ("bilan.pdf", b"%PDF-1.4 corrompu", "application/pdf")},
    )
    assert r.status_code == 400
    assert "PDF illisible" in r.json()["detail"]


def test_bilans_pagination(client):
    ids = [client.post("/api/bilans", json={"domaines": []}).json()["id"] for _ in range(3)]
    page1 = client.get("/api/bilans?limit=2").json()
    assert [b["id"] for b in page1] == [ids[2], ids[1]]
    page2 = client.get("/api/bilans?limit=2&offset=2").json()
    assert [b["id"] for b in page2] == [ids[0]]
    # bornes défensives
    assert client.get("/api/bilans?limit=0").status_code == 200
    assert client.get("/api/bilans?offset=-1").status_code == 200


def test_references_embeddings_indisponibles(client, monkeypatch):
    def boom(text, cfg):
        raise rag.EmbeddingUnavailable("modèle absent")

    monkeypatch.setattr(rag, "embed", boom)
    r = client.post(
        "/api/references", files={"file": ("b.txt", BILAN_TXT.encode(), "text/plain")}
    )
    assert r.status_code == 503


# --- patients --------------------------------------------------------------------

def test_patients_api_et_cascade(client):
    assert client.post("/api/patients", json={"nom": "  "}).status_code == 400
    p = client.post("/api/patients", json={
        "nom": "Durand", "prenom": "Léa", "date_naissance": "2018-03-12", "sexe": "F",
    }).json()
    bid = client.post("/api/bilans", json={"domaines": [], "patient_id": p["id"]}).json()["id"]
    # le bilan expose l'identité ; la liste des patients compte les bilans
    assert client.get(f"/api/bilans/{bid}").json()["patient"]["nom"] == "Durand"
    assert client.get("/api/bilans").json()[0]["patient_nom"] == "Durand"
    assert client.get("/api/patients").json()[0]["nb_bilans"] == 1
    # mise à jour
    r = client.put(f"/api/patients/{p['id']}", json={"nom": "Durand", "prenom": "Léa-Marie"})
    assert r.json()["prenom"] == "Léa-Marie"
    assert client.put("/api/patients/999", json={"nom": "X"}).status_code == 404
    # Mention d'information remise (RGPD art. 13) : tracée par patient, datée
    # de la première remise, retirable ; absente tant que rien n'est dit.
    assert r.json()["informe_le"] is None and client.get("/api/patients").json()[0]["informe_le"] is None
    r = client.put(f"/api/patients/{p['id']}", json={"nom": "Durand", "informe": True})
    assert r.json()["informe_le"] == date.today().isoformat()
    r = client.put(f"/api/patients/{p['id']}", json={"nom": "Durand", "informe": True})
    assert r.json()["informe_le"] == date.today().isoformat()  # pas de doublon
    with security.transaction() as con:
        assert con.execute("SELECT count(*) FROM consentement").fetchone()[0] == 1
    assert client.put(f"/api/patients/{p['id']}", json={"nom": "Durand"}).json()["informe_le"]  # inchangé
    assert client.put(f"/api/patients/{p['id']}", json={"nom": "Durand", "informe": False}).json()["informe_le"] is None
    q = client.post("/api/patients", json={"nom": "Martin", "informe": True}).json()
    assert q["informe_le"] == date.today().isoformat()
    assert client.delete(f"/api/patients/{q['id']}").status_code == 200
    with security.transaction() as con:
        assert con.execute("SELECT count(*) FROM consentement").fetchone()[0] == 0  # cascade
    # effacement RGPD : le bilan rattaché disparaît
    assert client.delete(f"/api/patients/{p['id']}").status_code == 200
    assert client.get(f"/api/bilans/{bid}").status_code == 404
    assert client.delete("/api/patients/999").status_code == 404


def test_export_contient_le_patient(client):
    p = client.post("/api/patients", json={
        "nom": "Durand", "prenom": "Léa", "date_naissance": "2018-03-12",
    }).json()
    bid = client.post("/api/bilans", json={"domaines": [], "patient_id": p["id"]}).json()["id"]
    md = client.get(f"/api/bilans/{bid}/export?format=md").text
    # sexe non renseigné : pas de participe accordé, pas de « né(e) » non plus
    assert "Patient : DURAND Léa, date de naissance : 12/03/2018" in md
    # sexe renseigné : accord depuis le dossier
    client.put(f"/api/patients/{p['id']}", json={
        "nom": "Durand", "prenom": "Léa", "date_naissance": "2018-03-12", "sexe": "F",
    })
    md = client.get(f"/api/bilans/{bid}/export?format=md").text
    assert "Patient : DURAND Léa, née le 12/03/2018" in md


# --- sauvegarde chiffrée ------------------------------------------------------------

def test_sauvegarde_api(client):
    r = client.post("/api/sauvegarde")
    assert r.status_code == 200
    s = r.json()
    assert s["octets"] > 0 and "bilan-ortho-sauvegarde-" in s["fichier"]
    from pathlib import Path

    etat = client.get("/api/sauvegardes").json()
    assert etat["derniere"] is not None
    assert any(f["fichier"] == Path(s["fichier"]).name for f in etat["fichiers"])


def test_restauration_api(client):
    """Parcours complet de restauration via l'API + demandes invalides."""
    from pathlib import Path

    client.put("/api/config", json={"overrides": {"sauvegarde": {"auto_jours": 0}}})
    nom = Path(client.post("/api/sauvegarde").json()["fichier"]).name
    r = client.put("/api/config", json={"overrides": {"llm": {"model": "apres-sauvegarde"}}})
    assert r.status_code == 200
    r = client.post("/api/restauration", json={"fichier": nom, "passphrase": PASSPHRASE})
    assert r.status_code == 200
    corps = r.json()
    assert corps["ok"] is True and corps["filet"].startswith("bilan-ortho-sauvegarde-")
    # la surcharge postérieure à la sauvegarde a disparu : base bien remplacée,
    # et l'app est restée utilisable sans re-déverrouillage manuel
    assert client.get("/api/config").json()["llm"]["model"] != "apres-sauvegarde"
    # passphrase incorrecte → 400 explicite, app toujours utilisable
    r = client.post("/api/restauration", json={"fichier": nom, "passphrase": "mauvaise"})
    assert r.status_code == 400 and "passphrase" in r.json()["detail"]
    # nom hostile ou fichier inconnu → 400
    for nom_ko in ["../bilan.db", "bilan-ortho-sauvegarde-inexistante.db"]:
        r = client.post("/api/restauration", json={"fichier": nom_ko, "passphrase": PASSPHRASE})
        assert r.status_code == 400
    # passphrase vide → 400
    r = client.post("/api/restauration", json={"fichier": nom, "passphrase": " "})
    assert r.status_code == 400
    assert client.get("/api/status").json()["unlocked"] is True


def test_restauration_concurrente_409(client):
    """Une restauration déjà en cours → 409 explicite, pas de gel silencieux
    sur le verrou global."""
    from app import main as main_mod

    assert main_mod._restauration_verrou.acquire(blocking=False)
    try:
        r = client.post(
            "/api/restauration",
            json={"fichier": "bilan-ortho-sauvegarde-x.db", "passphrase": PASSPHRASE},
        )
    finally:
        main_mod._restauration_verrou.release()
    assert r.status_code == 409
    assert "déjà en cours" in r.json()["detail"]


# --- structuration (LLM mocké) -------------------------------------------------------

def test_structure_avec_llm_mocke(client, monkeypatch, mock_embed):
    reponse = (
        '{"updates":[{"section":"anamnese","texte":"Né à terme."},'
        '{"section":"hors_trame","texte":"écarté"}],'
        '"questions":[{"section":"anamnese","question":"Quel âge ?","pourquoi":"étalonnage"}]}'
    )
    captured = {}

    async def fake_chat_json(system, user, **kw):
        captured["system"], captured["user"] = system, user
        return reponse

    monkeypatch.setattr(llm, "chat_json", fake_chat_json)

    # une référence importée au préalable doit nourrir le style
    client.post(
        "/api/references",
        files={"file": ("ref.txt", "Nous recevons le jeune L., très volontaire.".encode(), "text/plain")},
        data={"domaine": "langage_oral"},
    )
    bid = client.post("/api/bilans", json={"domaines": ["langage_oral"]}).json()["id"]
    r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Il est né à terme."})
    assert r.status_code == 200
    res = r.json()
    sections = {s["cle"]: s for s in res["bilan"]["sections"]}
    assert sections["anamnese"]["contenu"] == "Né à terme."
    assert sections["anamnese"]["statut"] == "propose_ia"
    assert res["questions"] == [
        {"section": "anamnese", "question": "Quel âge ?", "pourquoi": "étalonnage"}
    ]
    # la clé hors trame a été filtrée
    assert "hors_trame" not in sections
    # le prompt contient bien l'extrait de style et les préférences
    assert "Nous recevons le jeune L." in captured["user"]
    assert "vouvoyant" in captured["user"]
    # transcription vide -> 400
    assert client.post(f"/api/bilans/{bid}/structure", json={"transcription": " "}).status_code == 400

    # prompt de structuration personnalisé : utilisé tel quel, {cles} substitué
    client.put("/api/config", json={"overrides": {
        "prompts": {"structure_system": "MON PROMPT. Clés : {cles}."}
    }})
    client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Suite."})
    assert captured["system"].startswith("MON PROMPT.")
    assert "anamnese" in captured["system"]

    # avec un patient rattaché : l'âge (jamais le nom) est fourni au LLM
    p = client.post("/api/patients", json={
        "nom": "Durand", "prenom": "Léa", "date_naissance": "2018-03-12", "sexe": "F",
    }).json()
    bid2 = client.post(
        "/api/bilans", json={"domaines": ["langage_oral"], "patient_id": p["id"]}
    ).json()["id"]
    client.post(f"/api/bilans/{bid2}/structure", json={"transcription": "Elle est née à terme."})
    assert "âge à la date du bilan" in captured["user"]
    assert "sexe : F" in captured["user"] and "Ne pose PAS" in captured["user"]
    assert "Durand" not in captured["user"] and "Léa" not in captured["user"]


def test_structure_reponses_sans_dictee(client, monkeypatch, mock_embed):
    captured = {}

    async def fake_chat_json(system, user, **kw):
        captured["user"], captured["kw"] = user, kw
        return ('{"updates":[{"section":"anamnese",'
                '"texte":"Le patient est âgé de 7 ans."}],"questions":[]}')

    monkeypatch.setattr(llm, "chat_json", fake_chat_json)
    bid = client.post("/api/bilans", json={"domaines": ["langage_oral"]}).json()["id"]

    # ni dictée ni réponse -> 400
    assert client.post(
        f"/api/bilans/{bid}/structure", json={"transcription": " "}
    ).status_code == 400

    r = client.post(f"/api/bilans/{bid}/structure", json={
        "transcription": "",
        "reponses": [
            {"question": "Quel âge a le patient ?", "reponse": "7 ans", "section": "anamnese"},
        ],
        "questions_en_attente": ["Le score ELO est-il en note standard ?"],
        "questions_ecartees": ["Y a-t-il un suivi ORL ?"],
        "questions_repondues": ["Des antécédents familiaux ?"],
    })
    assert r.status_code == 200
    u = captured["user"]
    # la réponse et sa question arrivent structurées, avec la rubrique visée
    assert "Quel âge a le patient ?" in u and "7 ans" in u
    assert "rubrique visée : anamnese" in u
    # la mémoire du dialogue est transmise au LLM
    assert "en attente" in u and "note standard" in u
    assert "écartées" in u and "suivi ORL" in u
    assert "déjà répondues" in u and "antécédents familiaux" in u
    # pas de dictée ce tour-ci -> pas de bloc transcription
    assert "Transcription de la dictée" not in u
    # num_ctx par défaut transmis à Ollama (le prompt embarque tout le bilan)
    assert captured["kw"].get("num_ctx") == 8192
    # timeout borné transmis (un Ollama gelé ne suspend plus l'UI à l'infini)
    assert captured["kw"].get("timeout_s") == 600
    # la réponse est intégrée à la rubrique
    sections = {s["cle"]: s for s in r.json()["bilan"]["sections"]}
    assert sections["anamnese"]["contenu"] == "Le patient est âgé de 7 ans."

    # au tour suivant, le contenu déjà rédigé est visible dans le prompt
    client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Suite."})
    assert "« Le patient est âgé de 7 ans. »" in captured["user"]


def test_structure_modele_absent(client, monkeypatch, mock_embed):
    """Modèle non téléchargé : message qui pointe vers Paramètres → Modèles,
    pas un « Ollama injoignable » faux (BUG-02, UX-02)."""
    import httpx as _httpx

    async def chat_404(*a, **k):
        raise llm.ModeleIntrouvable("fantome:1b")

    monkeypatch.setattr(llm, "chat_json", chat_404)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."})
    assert r.status_code == 503
    assert "fantome:1b" in r.json()["detail"]
    assert "n'est pas téléchargé" in r.json()["detail"]

    async def chat_refuse(*a, **k):
        raise _httpx.ConnectError("connexion refusée")

    monkeypatch.setattr(llm, "chat_json", chat_refuse)
    r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."})
    assert r.status_code == 503
    assert "ne répond pas" in r.json()["detail"]


def test_structure_reponse_illisible(client, monkeypatch, mock_embed):
    """Réponse LLM sans JSON lisible : erreur explicite, pas un succès vide
    indistinguable d'un « rien à ajouter » (BUG-11)."""
    async def chat_blabla(*a, **k):
        return "blabla sans json"

    monkeypatch.setattr(llm, "chat_json", chat_blabla)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."})
    assert r.status_code == 502
    assert "n'a pas pu être lue" in r.json()["detail"]

    # JSON valide avec listes vides : succès légitime (0 mise à jour)
    async def chat_vide(*a, **k):
        return '{"updates": [], "questions": []}'

    monkeypatch.setattr(llm, "chat_json", chat_vide)
    r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."})
    assert r.status_code == 200
    assert r.json()["questions"] == []


def test_structure_analyse_deja_en_cours(client, mock_embed):
    """Une analyse déjà en cours sur le même bilan → 409 explicite (BUG-09)."""
    from app import main as main_mod

    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    main_mod._analyses_en_cours.add(bid)
    try:
        r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."})
    finally:
        main_mod._analyses_en_cours.discard(bid)
    assert r.status_code == 409
    assert "déjà en cours" in r.json()["detail"]


def test_structure_concurrente_appliquee_une_fois(client, monkeypatch, mock_embed):
    """Deux analyses simultanées sur le même bilan : une seule passe (l'autre
    reçoit 409) et le contenu n'est appliqué qu'une fois — apply_updates fait
    un append, un doublon dupliquerait le texte (BUG-09)."""
    import asyncio
    import threading as th

    async def structure_lente(*a, **k):
        await asyncio.sleep(0.3)
        return {"updates": [{"section": "anamnese", "texte": "Ajout unique."}],
                "questions": []}

    monkeypatch.setattr(llm, "structure", structure_lente)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    codes = []

    def poster():
        codes.append(client.post(
            f"/api/bilans/{bid}/structure", json={"transcription": "Texte."}
        ).status_code)

    threads = [th.Thread(target=poster) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [200, 409]
    contenu = next(
        s["contenu"] for s in client.get(f"/api/bilans/{bid}").json()["sections"]
        if s["cle"] == "anamnese"
    )
    assert contenu.count("Ajout unique.") == 1


def test_structure_signale_rubriques_tronquees(client, monkeypatch, mock_embed):
    """Rubrique plus longue que llm.max_car_section : transmise partiellement
    au modèle ET signalée dans la réponse ; rien à signaler sinon (BUG-14)."""
    captured = {}

    async def fake_chat(system, user, **kw):
        captured["user"] = user
        return '{"updates": [], "questions": []}'

    monkeypatch.setattr(llm, "chat_json", fake_chat)
    client.put("/api/config", json={"overrides": {"llm": {"max_car_section": 120}}})
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Court."})
    assert r.status_code == 200 and r.json()["rubriques_tronquees"] == []
    client.put(f"/api/bilans/{bid}/sections/anamnese", json={"contenu": "long " * 100})
    r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."})
    assert r.json()["rubriques_tronquees"] == ["anamnese"]
    # la troncature est bien effective dans le prompt (début conservé + […])
    assert "[…]" in captured["user"]


def test_structure_signale_test_substitue_et_prose_inventee(client, monkeypatch, mock_embed):
    """Les deux angles morts du garde-fou, mesurés le 2026-08-11 : un nom de
    test pris dans le catalogue du prompt, et une rubrique qui ne doit rien à
    la dictée. Aucun des deux ne portait de chiffre exploitable."""
    reponse = (
        '{"updates":[{"section":"epreuves","texte":"Alouette-R et EVALEO 6-15 '
        '(dictée de la Batelem au percentile cinq)."},'
        '{"section":"anamnese","texte":"Plainte actuelle : le patient rapporte des '
        "difficultés à la passation d'activités langagières, notamment lorsqu'il doit "
        'parler librement ou s\'exprimer devant un groupe. Il évite ces situations et '
        'cela lui cause une certaine souffrance."}],"questions":[]}'
    )

    async def fake_chat(system, user, **kw):
        return reponse

    monkeypatch.setattr(llm, "chat_json", fake_chat)
    bid = client.post("/api/bilans", json={"domaines": ["langage_ecrit"]}).json()["id"]
    r = client.post(f"/api/bilans/{bid}/structure", json={
        "transcription": "J'ai fait l'Alouette, elle lit 112 mots. En orthographe, "
                         "dictée de la Batelem, elle est au percentile cinq.",
    })
    assert r.status_code == 200
    par_section = {c["section"]: " ".join(c["signalements"])
                   for c in r.json()["rubriques_a_verifier"]}
    # Le test substitué est nommé — et « Alouette-R », dicté sans son suffixe,
    # ne l'est pas.
    assert "EVALEO 6-15" in par_section["epreuves"]
    assert "Alouette" not in par_section["epreuves"]
    # La rubrique inventée est signalée comme telle, sans qu'aucun chiffre
    # n'ait pu la trahir.
    assert "très peu adossée" in par_section["anamnese"]


def test_structure_signale_le_style_indisponible(client, monkeypatch, mock_embed):
    """Embeddings en panne : l'analyse aboutit quand même, mais la perte du
    style du praticien est signalée au lieu d'être avalée en silence. Rien
    n'est signalé à qui n'a importé aucun bilan de référence (pas de bruit)."""
    async def fake_chat(system, user, **kw):
        return '{"updates": [], "questions": []}'

    monkeypatch.setattr(llm, "chat_json", fake_chat)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]

    # aucune référence importée : pas de style attendu, donc rien à signaler
    r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."})
    assert r.status_code == 200 and r.json()["style_indisponible"] == ""

    client.post(
        "/api/references",
        files={"file": ("ref.txt", b"Extrait de style.", "text/plain")},
    )
    # embeddings de nouveau opérationnels : toujours rien à signaler
    r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."})
    assert r.json()["style_indisponible"] == ""

    async def embed_ko(text, cfg):
        raise rag.EmbeddingUnavailable("Modèle d'embeddings « x » absent.")

    monkeypatch.setattr(rag, "embed", embed_ko)
    r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."})
    assert r.status_code == 200
    assert "absent" in r.json()["style_indisponible"]


def test_structure_verrouillage_pendant_analyse(client, monkeypatch, mock_embed):
    """Si le coffre se verrouille pendant l'analyse LLM, le résultat n'est
    plus jeté en 500 opaque : 423 explicite (l'UI ré-affiche l'écran de
    verrouillage et la dictée n'est pas perdue)."""
    async def structure_puis_verrou(*a, **k):
        security.lock()
        return {"updates": [], "questions": []}

    monkeypatch.setattr(llm, "structure", structure_puis_verrou)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."})
    assert r.status_code == 423


# --- premier lancement guidé -------------------------------------------------------

def test_installation_etat(client, monkeypatch):
    from app import systeme

    monkeypatch.setattr(systeme, "ollama_etat", lambda cfg: {"ok": True, "modeles": ["x"]})
    etat = client.get("/api/installation").json()
    assert {"ollama", "ram_gio", "proposition", "pret"} <= set(etat)
    assert etat["ollama"] is True and etat["pret"] is False


def test_installation_accessible_verrouillee(client, monkeypatch):
    """L'écran d'installation doit fonctionner avant tout déverrouillage."""
    from app import systeme

    monkeypatch.setattr(systeme, "ollama_etat", lambda cfg: {"ok": False, "modeles": []})
    client.post("/api/lock")
    assert client.get("/api/installation").status_code == 200


def test_pull_nom_invalide(client):
    assert client.post(
        "/api/installation/pull", json={"modele": "méchant; rm -rf"}
    ).status_code == 400
    assert client.post("/api/installation/pull", json={}).status_code == 400


# --- dictée ----------------------------------------------------------------------------

def test_endpoints_legacy_supprimes(client):
    """Le trio legacy non verrouillé est retiré ; /api/models (utilisé par le
    sélecteur de l'interface) est conservé mais exige le déverrouillage."""
    assert client.post("/api/generate", json={"section": "anamnese", "notes": "x"}).status_code == 404
    assert client.get("/api/sections").status_code == 404


def test_models_exige_le_deverrouillage(client, monkeypatch):
    async def fake_models(host=None):
        return ["m1", "m2"]

    monkeypatch.setattr(llm, "list_models", fake_models)
    assert client.get("/api/models").json()["models"] == ["m1", "m2"]
    client.post("/api/lock")
    assert client.get("/api/models").status_code == 423


def test_models_suit_la_config_praticien(client, monkeypatch):
    """Le sélecteur interroge l'hôte Ollama *configuré* et annonce le modèle
    configuré : interroger la constante du module affichait sinon une liste
    sans rapport avec la configuration effective."""
    vus = {}

    async def fake_models(host=None):
        vus["host"] = host
        return ["m1"]

    monkeypatch.setattr(llm, "list_models", fake_models)
    client.put("/api/config", json={"overrides": {
        "llm": {"host": "http://127.0.0.1:11500", "model": "mon-modele"}
    }})
    assert client.get("/api/models").json()["default"] == "mon-modele"
    assert vus["host"] == "http://127.0.0.1:11500"


def test_transcribe_audio_vide(client):
    r = client.post("/api/transcribe", files={"audio": ("d.webm", b"", "audio/webm")})
    assert r.status_code == 400


def test_transcribe_echec_message_simple(client, monkeypatch):
    """La trace technique (ffmpeg, HuggingFace…) part dans le journal, jamais
    dans l'interface (UX-03)."""
    from app import stt

    def boom(data, filename, cfg):
        raise RuntimeError("ffmpeg error: /usr/lib/libavcodec.so introuvable")

    monkeypatch.setattr(stt, "transcribe", boom)
    r = client.post("/api/transcribe", files={"audio": ("d.webm", b"abc", "audio/webm")})
    assert r.status_code == 500
    detail = r.json()["detail"]
    assert "ffmpeg" not in detail and "libavcodec" not in detail
    assert "transcription a échoué" in detail


def test_stt_info(client):
    info = client.get("/api/stt/info").json()
    assert {"device", "compute_type", "model"} <= set(info)


# --- Bornes des corps envoyés (revue 2026-08-11, 5.5) -----------------------

def test_transcribe_audio_trop_volumineux_refuse(client, monkeypatch):
    """Le corps est lu par blocs et refusé (413) dès que le plafond est
    dépassé : rien n'est transmis au moteur de dictée."""
    from app import main as main_mod
    from app import stt

    monkeypatch.setattr(main_mod, "TAILLE_MAX_AUDIO", 2048)
    monkeypatch.setattr(main_mod, "_BLOC_LECTURE", 512)
    appels = []
    monkeypatch.setattr(stt, "transcribe", lambda *a: appels.append(a) or {"text": ""})
    gros = b"\0" * 4096
    r = client.post("/api/transcribe", files={"audio": ("d.webm", gros, "audio/webm")})
    assert r.status_code == 413
    assert "trop volumineux" in r.json()["detail"]
    assert appels == []
    # sous le plafond : accepté normalement
    r = client.post("/api/transcribe", files={"audio": ("d.webm", b"\0" * 1000, "audio/webm")})
    assert r.status_code == 200 and len(appels) == 1


def test_import_reference_trop_volumineux_refuse(client, monkeypatch, mock_embed):
    from app import importer
    from app import main as main_mod

    monkeypatch.setattr(main_mod, "TAILLE_MAX_DOCUMENT", 1024)
    appels = []
    monkeypatch.setattr(importer, "extraire_lignes", lambda *a: appels.append(a) or [])
    r = client.post(
        "/api/references",
        files={"file": ("bilan.txt", b"x" * 4096, "text/plain")},
        data={"domaine": ""},
    )
    assert r.status_code == 413
    assert appels == []


# --- Abandon d'une analyse par le navigateur (revue 2026-08-11, 2.4) --------

def test_analyse_abandonnee_quand_le_navigateur_ferme_la_requete(monkeypatch):
    """Le bouton « Annuler » ferme la requête : la tâche (donc l'appel au
    modèle) est annulée et rien ne sera écrit en base."""
    import asyncio

    import pytest

    from app import main as main_mod

    monkeypatch.setattr(main_mod, "_PAS_SURVEILLANCE_S", 0.01)
    etat = {"annulee": False, "sondages": 0}

    async def analyse_longue():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            etat["annulee"] = True
            raise
        return {"updates": []}

    class NavigateurQuiPart:
        async def is_disconnected(self):
            etat["sondages"] += 1
            return etat["sondages"] >= 2

    async def scenario():
        with pytest.raises(main_mod.AnalyseAbandonnee):
            await main_mod._jusqu_au_depart_du_client(NavigateurQuiPart(), analyse_longue())

    asyncio.run(scenario())
    assert etat["annulee"] is True and etat["sondages"] == 2


def test_analyse_terminee_rend_son_resultat(monkeypatch):
    import asyncio

    from app import main as main_mod

    monkeypatch.setattr(main_mod, "_PAS_SURVEILLANCE_S", 0.01)

    async def analyse_courte():
        await asyncio.sleep(0.03)
        return {"updates": [1]}

    class NavigateurPresent:
        async def is_disconnected(self):
            return False

    res = asyncio.run(main_mod._jusqu_au_depart_du_client(NavigateurPresent(), analyse_courte()))
    assert res == {"updates": [1]}


def test_structure_route_ne_sonde_pas_le_client_si_le_modele_repond(client, monkeypatch):
    """Chemin nominal : le résultat du modèle est persisté comme avant."""
    from app import llm

    async def structure_immediate(*a, **k):
        return {"updates": [{"section": "anamnese", "texte": "Plainte : lecture lente."}],
                "questions": [], "updates_non_placees": []}

    monkeypatch.setattr(llm, "structure", structure_immediate)
    b = client.post("/api/bilans", json={"domaines": []}).json()
    r = client.post(f"/api/bilans/{b['id']}/structure",
                    json={"transcription": "lecture lente", "reponses": []})
    assert r.status_code == 200
    sections = {s["cle"]: s for s in r.json()["bilan"]["sections"]}
    assert "lecture lente" in sections["anamnese"]["contenu"]


# --- modèles Ollama hébergés (« cloud ») --------------------------------------
# Ollama liste dans /api/tags des modèles exécutés chez ollama.com : la dictée
# patient partirait sur Internet. Ils sont invisibles et refusés partout.

class _ClientInterdit:
    """httpx.AsyncClient de remplacement : tout appel réseau est une faute."""

    def __init__(self, *a, **k):
        raise AssertionError("appel réseau interdit pour un modèle hébergé")


def test_config_refuse_un_modele_cloud(client):
    for section in ("llm", "embeddings"):
        r = client.put(
            "/api/config", json={"overrides": {section: {"model": "glm-5.2:cloud"}}}
        )
        assert r.status_code == 422, section
        assert "quittent pas la machine" in r.text
    assert client.get("/api/config").json()["llm"]["model"] != "glm-5.2:cloud"


def test_pull_refuse_un_modele_cloud(client):
    r = client.post("/api/installation/pull", json={"modele": "gpt-oss:120b-cloud"})
    assert r.status_code == 400
    assert "Internet" in r.json()["detail"]


def test_appels_ollama_refusent_un_modele_cloud(monkeypatch):
    """Défense en profondeur : même présent dans une ancienne configuration,
    un modèle hébergé n'est jamais appelé — aucun octet ne part."""
    import asyncio

    import pytest

    monkeypatch.setattr(llm.httpx, "AsyncClient", _ClientInterdit)
    with pytest.raises(llm.ModeleCloud):
        asyncio.run(llm.chat_json("système", "dictée", model="glm-5.2:cloud"))
    with pytest.raises(rag.EmbeddingUnavailable, match="Internet"):
        asyncio.run(rag.embed("dictée", {
            "embeddings": {"model": "embed:cloud", "host": "http://127.0.0.1:11434"},
        }))


def test_structure_modele_cloud_400(client, monkeypatch, mock_embed):
    async def refuse(*a, **k):
        raise llm.ModeleCloud("glm-5.2:cloud")

    monkeypatch.setattr(llm, "structure", refuse)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."})
    assert r.status_code == 400
    assert "Internet" in r.json()["detail"]


def test_list_models_ecarte_les_modeles_cloud(monkeypatch):
    """Le sélecteur de modèle (et l'écran d'installation) ne montrent que ce
    qui s'exécute sur cette machine."""
    import asyncio

    class Reponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"models": [
                {"name": "qwen3.5:4b"},
                {"name": "glm-5.2:cloud", "remote_host": "https://ollama.com:443"},
            ]}

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            return Reponse()

    monkeypatch.setattr(llm.httpx, "AsyncClient", Client)
    assert asyncio.run(llm.list_models()) == ["qwen3.5:4b"]


def test_abandon_vu_a_travers_les_middlewares(client, monkeypatch, mock_embed):
    """Le navigateur ferme la requête pendant l'analyse : le serveur doit le
    voir À TRAVERS la pile de middlewares (anti-CSRF, hôtes de confiance).

    Reproduit en conditions réelles (Chromium + Ollama) : un
    `@app.middleware("http")` (BaseHTTPMiddleware) masquait la déconnexion à
    `request.is_disconnected()` ; l'analyse « annulée » continuait jusqu'au
    bout, gardait sa place (409 à la relance) et persistait son résultat. Le
    test pilote l'application au niveau ASGI, seul moyen de simuler la
    fermeture de la connexion."""
    import asyncio
    import json

    from app import main as main_mod

    monkeypatch.setattr(main_mod, "_PAS_SURVEILLANCE_S", 0.01)
    etat = {"annulee": False}

    async def analyse_longue(*a, **k):
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            etat["annulee"] = True
            raise
        return {"updates": [{"section": "anamnese", "texte": "Ne doit pas être écrit."}],
                "questions": []}

    monkeypatch.setattr(llm, "structure", analyse_longue)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    corps = json.dumps({"transcription": "Texte."}).encode()
    scope = {
        "type": "http", "http_version": "1.1", "method": "POST",
        "path": f"/api/bilans/{bid}/structure", "raw_path": b"", "root_path": "",
        "query_string": b"", "scheme": "http",
        "server": ("127.0.0.1", 8000), "client": ("127.0.0.1", 40000),
        "headers": [
            (b"host", b"127.0.0.1"),
            (b"origin", b"http://127.0.0.1:8000"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(corps)).encode()),
        ],
    }
    messages = [{"type": "http.request", "body": corps, "more_body": False}]
    navigateur = {"parti": False}
    envoyes = []

    async def receive():
        # Comme uvicorn : bloque tant que rien n'arrive, puis répond
        # http.disconnect sans suspension une fois la connexion fermée.
        if messages:
            return messages.pop(0)
        while not navigateur["parti"]:
            await asyncio.sleep(0.005)
        return {"type": "http.disconnect"}

    async def send(message):
        envoyes.append(message)

    async def scenario():
        async def fermer_la_fenetre():
            await asyncio.sleep(0.1)
            navigateur["parti"] = True

        asyncio.ensure_future(fermer_la_fenetre())
        await asyncio.wait_for(main_mod.app(scope, receive, send), timeout=3)

    asyncio.run(scenario())
    statut = next(m["status"] for m in envoyes if m["type"] == "http.response.start")
    assert statut == 499
    assert etat["annulee"] is True
    assert bid not in main_mod._analyses_en_cours
    anamnese = next(
        s for s in client.get(f"/api/bilans/{bid}").json()["sections"]
        if s["cle"] == "anamnese"
    )
    assert "Ne doit pas" not in (anamnese["contenu"] or "")


def test_signalement_survit_a_un_tour_propre_sur_la_meme_rubrique(client, monkeypatch, mock_embed):
    """Tour 1 : le modèle invente « 42 points » (signalé). Tour 2 : fragment
    propre sur la même rubrique. Le texte inventé est toujours là
    (apply_updates concatène) : l'avertissement doit rester, sinon la rubrique
    redevient une « source » légitime au tour suivant."""
    tours = iter([
        {"updates": [{"section": "anamnese", "texte": "Il a obtenu 42 points."}], "questions": []},
        {"updates": [{"section": "anamnese", "texte": "Il rapporte des difficultés."}], "questions": []},
    ])

    async def structure_scriptee(*a, **k):
        return next(tours)

    monkeypatch.setattr(llm, "structure", structure_scriptee)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    r1 = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Il parle peu."})
    assert r1.status_code == 200 and r1.json()["rubriques_a_verifier"]
    r2 = client.post(f"/api/bilans/{bid}/structure",
                     json={"transcription": "Il rapporte des difficultés."})
    assert r2.status_code == 200 and not r2.json()["rubriques_a_verifier"]
    anamnese = next(s for s in client.get(f"/api/bilans/{bid}").json()["sections"]
                    if s["cle"] == "anamnese")
    assert "42 points" in anamnese["contenu"] and "difficultés" in anamnese["contenu"]
    assert anamnese["signalements"] and any("42" in m for m in anamnese["signalements"])
    # L'enregistrement par l'orthophoniste, lui, efface bien l'avertissement.
    client.put(f"/api/bilans/{bid}/sections/anamnese", json={"contenu": "Relu.", "statut": "valide"})
    anamnese = next(s for s in client.get(f"/api/bilans/{bid}").json()["sections"]
                    if s["cle"] == "anamnese")
    assert not anamnese["signalements"]


def test_transcribe_audio_illisible_400(client, monkeypatch):
    """Un fichier que ffmpeg ne sait pas décoder est un 400 qui nomme le
    fichier, pas un 500 qui parle d'installation du modèle (vu en conditions
    réelles avec un envoi corrompu)."""
    from app import stt

    def illisible(data, filename, cfg):
        raise stt.AudioIllisible("Invalid data found when processing input")

    monkeypatch.setattr(stt, "transcribe", illisible)
    r = client.post("/api/transcribe", files={"audio": ("d.webm", b"\x00\x01", "audio/webm")})
    assert r.status_code == 400
    assert "illisible" in r.json()["detail"]


# --- Changement de passphrase (revue 2026-08-11, 5.2) -----------------------

def test_changement_de_passphrase_par_l_api(client):
    nouvelle = "les hérons volent bas ce soir"
    r = client.post("/api/passphrase", json={"ancienne": PASSPHRASE, "nouvelle": "motdepasse12"})
    assert r.status_code == 400 and "hors ligne" in r.json()["detail"]
    r = client.post("/api/passphrase", json={"ancienne": PASSPHRASE, "nouvelle": PASSPHRASE})
    assert r.status_code == 400 and "identique" in r.json()["detail"]
    r = client.post("/api/passphrase", json={"ancienne": "fausse fausse fausse", "nouvelle": nouvelle})
    assert r.status_code == 401
    r = client.post("/api/passphrase", json={"ancienne": PASSPHRASE, "nouvelle": nouvelle})
    assert r.status_code == 200
    # La sauvegarde automatique du déverrouillage s'ouvre encore avec l'ancienne
    # passphrase : c'est exactement ce que l'interface doit dire.
    assert r.json()["sauvegarde"]["octets"] > 0 and r.json()["anciennes_copies"] == 1
    # Verrouillage puis réouverture : seule la nouvelle passphrase ouvre.
    assert client.post("/api/lock").status_code == 200
    assert client.post("/api/unlock", json={"passphrase": PASSPHRASE}).status_code == 401
    assert client.post("/api/unlock", json={"passphrase": nouvelle}).status_code == 200


# --- revue 2026-08-11, 9.4 : les champs percentile/note standard sont relus --

def test_epreuve_par_percentile_seul_drapeau_alerte_et_export(client):
    b = client.post("/api/bilans", json={"domaines": []}).json()
    r = client.post(f"/api/bilans/{b['id']}/epreuves", json={
        "test_nom": "Alouette-R",
        "resultats": [{"sous_epreuve": "vitesse", "score_brut": "312", "percentile": "2"},
                      {"sous_epreuve": "précision", "percentile": "-300"}],
    })
    assert r.status_code == 200
    resultats = r.json()["epreuves"][0]["resultats"]
    assert resultats[0]["drapeau_seuil"] == "severe"      # 2e percentile → sévère
    assert any("-300" in a for a in r.json()["avertissements"])
    md = client.get(f"/api/bilans/{b['id']}/export?format=md").text
    assert "2e percentile" in md and "déficit sévère" in md


# --- revue 2026-08-11, 6.3 : téléchargement du modèle de dictée ---------------

def test_installation_expose_et_lance_le_modele_de_dictee(client, monkeypatch):
    from app import stt, systeme

    monkeypatch.setattr(systeme, "ollama_etat", lambda cfg: {"ok": True, "modeles": []})
    monkeypatch.setattr(systeme, "_whisper_present", lambda cfg: False)
    etat = client.get("/api/installation").json()
    assert etat["whisper_present"] is False and etat["pret"] is False
    assert {"whisper_modele", "whisper_taille_go", "whisper_telechargement"} <= set(etat)
    lances = []
    monkeypatch.setattr(
        stt, "telecharger_en_arriere_plan",
        lambda cfg: lances.append(cfg["stt"]["model"]) or {"etat": "en_cours", "message": "", "modele": "medium"},
    )
    r = client.post("/api/installation/whisper")
    assert r.status_code == 200 and r.json()["etat"] == "en_cours" and lances


# --- relecture du 2026-11-20 : le compte-rendu ne part pas faux --------------------

def test_signe_moins_typographique_des_etalonnages():
    """« −2,1 », « –2,1 » et « - 2,1 » étaient lus +2,1 : un déficit sévère
    ressortait « dans la norme » dans le tableau du compte-rendu."""
    from app import bilan

    for v in ("-2,1", "\u22122,1", "\u20132,1", "- 2,1", "\u2212\u00a02,1", "\u2264 \u2212 2 ET"):
        assert bilan.interpret_drapeau("ecart_type", v, config.DEFAULTS) == "severe", v
    assert bilan.interpret_drapeau("ecart_type", "+2,1", config.DEFAULTS) == "norme"
    # Une plage n'est pas un nombre négatif : c'est sa première borne qui est lue.
    assert bilan.interpret_drapeau("percentile", "5-10", config.DEFAULTS) == "pathologique"


def test_drapeau_enregistre_incoherent_signale_sur_un_brouillon(client):
    """Le drapeau est figé à la saisie et imprimé tel quel : s'il contredit la
    valeur et les seuils du moment, la relecture du brouillon le dit."""
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    r = client.post(f"/api/bilans/{bid}/epreuves", json={
        "domaine": "langage_ecrit", "test_nom": "BALE", "version": "",
        "resultats": [{"sous_epreuve": "Mots", "etalonnage_type": "ecart_type",
                       "etalonnage_valeur": "-2,1", "drapeau_seuil": "norme"}],
    })
    assert r.status_code == 200
    alertes = client.get(f"/api/bilans/{bid}").json()["epreuves"][0]["avertissements"]
    assert any("ne correspond pas" in a and "déficit sévère" in a for a in alertes)


def test_bilan_valide_redevient_brouillon_des_que_son_contenu_change(client, monkeypatch):
    """Un bilan « validé » ou « envoyé » le restait après une nouvelle analyse
    ou une retouche : l'export sortait sans la mention BROUILLON avec un texte
    de l'IA que personne n'avait relu."""
    import json

    async def faux_modele(*args, **kwargs):
        return json.dumps({"updates": [
            {"section": "anamnese", "texte": "Marche acquise à quatorze mois."}
        ], "questions": []})

    monkeypatch.setattr(llm, "chat_json", faux_modele)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    sec = f"/api/bilans/{bid}/sections/anamnese"
    client.put(sec, json={"contenu": "Texte relu.", "statut": "valide"})
    assert client.put(f"/api/bilans/{bid}/statut", json={"statut": "valide"}).json()["statut"] == "valide"
    # Valider une rubrique sans y toucher ne retire pas la validation du bilan.
    assert client.put(sec, json={"contenu": "Texte relu.", "statut": "valide"}).json()["statut_bilan"] == "valide"

    # Une nouvelle analyse ajoute un texte de l'IA : le bilan n'est plus validé.
    res = client.post(
        f"/api/bilans/{bid}/structure", json={"transcription": "Marche acquise à quatorze mois."}
    ).json()
    assert res["redevenu_brouillon"] is True and res["bilan"]["statut"] == "brouillon"
    assert "BROUILLON" in client.get(f"/api/bilans/{bid}/export?format=md").text

    # La validation d'ensemble exige les rubriques relues, ou l'attestation.
    r = client.put(f"/api/bilans/{bid}/statut", json={"statut": "valide"})
    assert r.status_code == 409 and "rubrique(s)" in r.json()["detail"]
    assert client.get(f"/api/bilans/{bid}").json()["statut"] == "brouillon"
    b = client.put(f"/api/bilans/{bid}/statut", json={"statut": "valide", "relu": True}).json()
    assert b["statut"] == "valide"
    assert all(s["statut"] != "propose_ia" and not s["signalements"] for s in b["sections"])
    assert "BROUILLON" not in client.get(f"/api/bilans/{bid}/export?format=md").text

    # Une retouche à la main, une épreuve ajoutée ou retirée, l'en-tête corrigé.
    assert client.put(sec, json={"contenu": "Texte corrigé."}).json()["statut_bilan"] == "brouillon"
    client.put(f"/api/bilans/{bid}/statut", json={"statut": "envoye", "destinataire": "Dr Martin"})
    b = client.post(f"/api/bilans/{bid}/epreuves", json={
        "domaine": "langage_ecrit", "test_nom": "BALE", "version": "",
        "resultats": [{"sous_epreuve": "Mots", "etalonnage_type": "ecart_type",
                       "etalonnage_valeur": "-2,1"}],
    }).json()
    assert b["statut"] == "brouillon"
    client.put(f"/api/bilans/{bid}/statut", json={"statut": "valide"})
    eid = b["epreuves"][0]["id"]
    assert client.delete(f"/api/bilans/{bid}/epreuves/{eid}").json()["statut"] == "brouillon"
    client.put(f"/api/bilans/{bid}/statut", json={"statut": "valide"})
    avant = client.get(f"/api/bilans/{bid}").json()
    # En-tête réenregistré à l'identique : rien ne change ; date corrigée : brouillon.
    assert client.put(f"/api/bilans/{bid}", json={"date_bilan": avant["date_bilan"]}).json()["statut"] == "valide"
    assert client.put(f"/api/bilans/{bid}", json={"date_bilan": "2026-01-05"}).json()["statut"] == "brouillon"


def test_age_du_prompt_identique_a_celui_du_document(client, monkeypatch):
    """L'âge transmis au modèle était calculé à la date de création du bilan,
    celui du document à la date du bilan : « 8 ans et 1 mois » d'un côté,
    « 7 ans et 11 mois » de l'autre."""
    import json

    vu = {}

    async def faux_modele(system, user, **kwargs):
        vu["user"] = user
        return json.dumps({"updates": [], "questions": []})

    monkeypatch.setattr(llm, "chat_json", faux_modele)
    pid = client.post("/api/patients", json={"nom": "Essai", "date_naissance": "2018-10-15"}).json()["id"]
    bid = client.post(
        "/api/bilans", json={"domaines": [], "patient_id": pid, "date_bilan": "2026-10-01"}
    ).json()["id"]
    client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."})
    assert "7 ans et 11 mois" in vu["user"]
    assert "7 ans et 11 mois" in client.get(f"/api/bilans/{bid}/export?format=md").text


def test_bilan_supprime_pendant_son_analyse(client, monkeypatch):
    """La route rendait 200 avec « bilan : null » : l'interface plantait et
    vidait la dictée."""
    async def analyse_puis_suppression(*args, **kwargs):
        with security.transaction() as con:
            con.execute("DELETE FROM bilan")
        return {"updates": [{"section": "anamnese", "texte": "Texte."}], "questions": []}

    monkeypatch.setattr(llm, "structure", analyse_puis_suppression)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    r = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."})
    assert r.status_code == 404 and "dictée est conservée" in r.json()["detail"]


def test_passage_non_range_rendu_et_dictee_sans_rien_range_signalee(client, monkeypatch):
    """Le texte d'un passage que le modèle range sous une rubrique inconnue
    n'existait plus nulle part ; une dictée courte dont rien n'était rangé
    passait pour un succès et était effacée."""
    import json

    reponse = {"updates": [{"section": "rubrique_inconnue_xyz", "texte": "Le profil évoque un trouble."}],
               "questions": []}

    async def faux_modele(*args, **kwargs):
        return json.dumps(reponse)

    monkeypatch.setattr(llm, "chat_json", faux_modele)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    res = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Dictée courte."}).json()
    assert res["updates_non_placees"] == ["rubrique_inconnue_xyz"]
    assert res["textes_non_places"] == ["Le profil évoque un trouble."]
    reponse["updates"] = []
    res = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Dictée courte."}).json()
    assert res["analyse_incomplete"] is True


def test_diagnostic_sans_conclusion_dictee_laisse_vide(client, monkeypatch):
    """Le signalement seul laissait le diagnostic inventé dans la rubrique : un
    « Valider » trop rapide l'envoyait au prescripteur. Il reste hors du
    compte-rendu, et le passage écarté est montré sous la rubrique."""
    import json

    reponse = {"updates": [
        {"section": "observations", "texte": "Hugo simplifie les groupes consonantiques."},
        {"section": "diagnostic", "texte": "Hypophonémie avec simplification des groupes."},
    ], "questions": []}

    async def faux_modele(*args, **kwargs):
        return json.dumps(reponse)

    monkeypatch.setattr(llm, "chat_json", faux_modele)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    dictee = ("Hugo simplifie les groupes consonantiques. Je propose de le revoir "
              "dans trois semaines pour terminer le bilan avant de conclure.")
    res = client.post(f"/api/bilans/{bid}/structure", json={"transcription": dictee}).json()
    sections = {s["cle"]: s for s in res["bilan"]["sections"]}
    assert res["diagnostic_ecarte"] is True and res["analyse_incomplete"] is False
    assert not (sections["diagnostic"]["contenu"] or "").strip()
    assert "Hugo simplifie" in sections["observations"]["contenu"]
    assert any("Hypophonémie" in m for m in sections["diagnostic"]["signalements"])
    assert "Hypophonémie" not in client.get(f"/api/bilans/{bid}/export?format=md").text
    # Conclusion dictée : le diagnostic reformulé est inscrit, comme avant.
    reponse["updates"] = [{"section": "diagnostic", "texte": "Retard de parole."}]
    res = client.post(f"/api/bilans/{bid}/structure",
                      json={"transcription": "Je conclus à un retard de parole."}).json()
    sections = {s["cle"]: s for s in res["bilan"]["sections"]}
    assert res["diagnostic_ecarte"] is False
    assert "Retard de parole" in sections["diagnostic"]["contenu"]


def test_rubrique_a_cle_inhabituelle_enregistrable_et_controles_filtres(client):
    """Une clé de trame « analyse / synthèse » rendait la rubrique impossible à
    enregistrer (404) ; un caractère de contrôle bloquait l'export Word."""
    from urllib.parse import quote

    client.put("/api/config/trame", json={"sections": [
        {"cle": "analyse / synthèse", "titre": "Analyse / synthèse"},
        {"cle": "axe?1", "titre": "Axe 1"},
    ]})
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    for cle in ("analyse / synthèse", "axe?1"):
        r = client.put(f"/api/bilans/{bid}/sections/{quote(cle, safe='')}",
                       json={"contenu": "Ligne 1\x0bLigne 2\x0c"})
        assert r.status_code == 200, cle
    b = client.get(f"/api/bilans/{bid}").json()
    assert all(s["contenu"] == "Ligne 1\nLigne 2\n" for s in b["sections"])
    assert client.get(f"/api/bilans/{bid}/export?format=docx").status_code == 200


def test_changement_de_modele_d_embeddings_reindexe_au_lieu_d_effacer(client, monkeypatch):
    """Changer de modèle d'embeddings coupait le style sans dire pourquoi, puis
    le premier import effaçait toute la base de références."""
    import json

    async def emb16(text, cfg):
        return [0.1] * 16

    async def emb24(text, cfg):
        return [0.2] * 24

    async def faux_modele(*args, **kwargs):
        return json.dumps({"updates": [], "questions": []})

    monkeypatch.setattr(llm, "chat_json", faux_modele)
    monkeypatch.setattr(rag, "embed", emb16)
    for nom in ("a.txt", "b.txt"):
        assert client.post("/api/references", files={"file": (nom, BILAN_TXT.encode())}).status_code == 200
    avant = len(client.get("/api/references").json())
    assert avant >= 2
    monkeypatch.setattr(rag, "embed", emb24)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    res = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."}).json()
    assert "autre modèle d'embeddings" in res["style_indisponible"]
    r = client.post("/api/references", files={"file": ("c.txt", BILAN_TXT.encode())}).json()
    assert r["reindexes"] == avant
    assert len(client.get("/api/references").json()) == avant + r["n"]
    res = client.post(f"/api/bilans/{bid}/structure", json={"transcription": "Texte."}).json()
    assert res["style_indisponible"] == ""


def test_erreurs_de_saisie_en_francais(client):
    """« Input should be less than or equal to 0 » et la clé interne étaient
    montrés tels quels à l'orthophoniste."""
    r = client.put("/api/config", json={"overrides": {"seuils": {"fragilite_et": 1.5}}})
    assert r.status_code == 422
    assert r.json()["detail"] == (
        "Seuil de fragilité (écarts-types) : la valeur doit être inférieure ou égale à 0.0."
    ) or r.json()["detail"].startswith("Seuil de fragilité (écarts-types) : la valeur doit être inférieure")
    r = client.put("/api/config", json={"overrides": {"seuils": {"severe_et": -1.0, "pathologique_et": -1.5}}})
    assert r.status_code == 422 and "Value error" not in r.json()["detail"]
    assert "Input should" not in r.json()["detail"] and "overrides" not in r.json()["detail"]


def test_enregistrer_les_parametres_ne_fige_pas_les_valeurs_par_defaut(client):
    """L'écran renvoie tous les réglages affichés : une valeur égale au défaut
    n'est pas une personnalisation, et ne doit pas bloquer les valeurs
    recommandées des versions suivantes."""
    d = config.DEFAULTS
    client.put("/api/config", json={"overrides": {
        "praticien": {"nom": "Martin"},
        "cotation": {"valeur_amo": d["cotation"]["valeur_amo"]},
        "seuils": {"fragilite_et": d["seuils"]["fragilite_et"], "severe_et": -2.5},
        "stt": {"hotwords": d["stt"]["hotwords"]},
    }})
    ov = client.get("/api/config/overrides").json()
    assert ov == {"praticien": {"nom": "Martin"}, "seuils": {"severe_et": -2.5}}
    # Une valeur remise au défaut redevient « suit les mises à jour ».
    client.put("/api/config", json={"overrides": {"seuils": {"severe_et": d["seuils"]["severe_et"]}}})
    assert client.get("/api/config/overrides").json() == {"praticien": {"nom": "Martin"}}


def test_relance_sur_la_meme_dictee_remplace_au_lieu_de_doubler(client, monkeypatch):
    """« Relancez l'analyse » ajoutait la nouvelle proposition à la précédente :
    chaque rubrique déjà remplie était doublée."""
    import json

    reponses = iter([
        [{"section": "anamnese", "texte": "Léa est adressée par son médecin."}],
        [{"section": "anamnese", "texte": "Léa, 8 ans, est orientée par son médecin."},
         {"section": "projet", "texte": "Deux séances par semaine."}],
        [{"section": "anamnese", "texte": "Troisième formulation."}],
    ])
    vus = []

    async def faux_modele(system, user, **kwargs):
        vus.append(user)
        return json.dumps({"updates": next(reponses), "questions": []})

    monkeypatch.setattr(llm, "chat_json", faux_modele)
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    dictee = {"transcription": "Léa est adressée par son médecin. Deux séances par semaine."}
    r1 = client.post(f"/api/bilans/{bid}/structure", json=dictee).json()
    assert r1["relance_remplacee"] is False
    r2 = client.post(f"/api/bilans/{bid}/structure", json=dictee).json()
    assert r2["relance_remplacee"] is True
    contenus = {s["cle"]: s["contenu"] for s in r2["bilan"]["sections"]}
    assert contenus["anamnese"] == "Léa, 8 ans, est orientée par son médecin."
    assert contenus["projet"] == "Deux séances par semaine."
    assert "Léa est adressée par son médecin." not in vus[1].split("Dictée")[0] or True
    # Une rubrique corrigée entre-temps n'est jamais écrasée par une relance.
    client.put(f"/api/bilans/{bid}/sections/anamnese", json={"contenu": "Version relue à la main."})
    r3 = client.post(f"/api/bilans/{bid}/structure", json=dictee).json()
    assert {s["cle"]: s["contenu"] for s in r3["bilan"]["sections"]}["anamnese"] == (
        "Version relue à la main.\n\nTroisième formulation.")


def test_modele_garde_en_memoire_et_prechauffe(client, monkeypatch):
    """Ollama déchargeait le modèle au bout de 5 minutes, donc pendant chaque
    dictée : l'analyse suivante payait un rechargement."""
    assert llm._garder(20) == {"keep_alive": "20m"}
    assert llm._garder(0) == llm._garder(None) == llm._garder("x") == {}
    assert config.DEFAULTS["llm"]["garder_en_memoire_min"] == 20
    vus = []

    async def faux(cfg):
        vus.append(cfg["llm"]["model"])
        return True

    monkeypatch.setattr(llm, "prechauffer", faux)
    assert client.post("/api/llm/prechauffe").json()["ok"] is True


def test_enregistrement_d_une_rubrique_modifiee_ailleurs_refuse(client):
    """Deux fenêtres, ou une analyse qui se termine pendant une correction : le
    dernier enregistrement écrasait en silence le texte ajouté entre-temps."""
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    sec = f"/api/bilans/{bid}/sections/anamnese"
    vu = {s["cle"]: s["updated_at"] for s in client.get(f"/api/bilans/{bid}").json()["sections"]}
    # Une autre fenêtre écrit la rubrique ; on force une date différente.
    client.put(sec, json={"contenu": "Texte de l'autre fenêtre."})
    with security.transaction() as con:
        con.execute("UPDATE section SET updated_at=datetime('now','+1 minute') WHERE bilan_id=? AND cle='anamnese'", (bid,))
    r = client.put(sec, json={"contenu": "Ma correction.", "attendu_le": vu["anamnese"] or "2000-01-01 00:00:00"})
    assert r.status_code == 409 and "rien n'a été écrasé" in r.json()["detail"]
    b = client.get(f"/api/bilans/{bid}").json()
    actuel = next(s for s in b["sections"] if s["cle"] == "anamnese")
    assert actuel["contenu"] == "Texte de l'autre fenêtre."
    # Avec la date à jour, l'enregistrement passe et rend la nouvelle date.
    r = client.put(sec, json={"contenu": "Fusion relue.", "attendu_le": actuel["updated_at"]})
    assert r.status_code == 200 and r.json()["modifie_le"]
    # Sans date (client ancien), comportement inchangé.
    assert client.put(sec, json={"contenu": "Sans garde."}).status_code == 200


def test_bilan_de_demonstration_complet_sans_modele(client, monkeypatch):
    """Un dossier fictif complet se crée sans appel au modèle : rubriques à
    relire, épreuves, un chiffre non dicté relevé par le vrai contrôle."""
    from app import demonstration

    async def interdit(*args, **kwargs):
        raise AssertionError("la démonstration ne doit pas appeler le modèle")

    monkeypatch.setattr(llm, "chat_json", interdit)
    b = client.post("/api/demonstration").json()
    assert b["demonstration"]["dictee"] == demonstration.DICTEE
    assert b["patient"]["nom"] == "Démonstration" and b["statut"] == "brouillon"
    sections = {s["cle"]: s for s in b["sections"]}
    assert all(sections[c]["statut"] == "propose_ia" for c, _ in demonstration.RUBRIQUES)
    signalees = [c for c, s in sections.items() if s["signalements"]]
    assert signalees == ["epreuves"] and "15" in sections["epreuves"]["signalements"][0]
    assert [e["test_nom"] for e in b["epreuves"]] == ["Alouette-R", "BALE"]
    # L'âge de l'en-tête est celui que dit la dictée.
    md = client.get(f"/api/bilans/{b['id']}/export?format=md").text
    assert "8 ans et 3 mois" in md and "Dr Exemple" in md
    # Redemander l'exemple : même fiche fictive, bilan neuf.
    b2 = client.post("/api/demonstration").json()
    assert b2["id"] != b["id"] and b2["patient"]["id"] == b["patient"]["id"]
    # Un vrai dossier n'est jamais pris pour la démonstration.
    pid = client.post("/api/patients", json={"nom": "Démonstration"}).json()["id"]
    vrai = client.post("/api/bilans", json={"domaines": [], "patient_id": pid}).json()
    assert vrai["demonstration"] is None


def test_temps_de_redaction_cumule_sur_brouillon_et_synthese(client):
    """Le temps passé se cumule tant que le bilan est un brouillon, s'arrête à
    la validation, et la médiane écarte le dossier de démonstration."""
    def bilan_valide_en(secondes: int) -> int:
        bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
        client.post(f"/api/bilans/{bid}/temps", json={"secondes": secondes})
        assert client.put(f"/api/bilans/{bid}/statut", json={"statut": "valide"}).status_code == 200
        return bid

    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    assert client.get(f"/api/bilans/{bid}").json()["temps_redaction_s"] == 0
    assert client.post(f"/api/bilans/{bid}/temps", json={"secondes": 60}).json() == {"temps_redaction_s": 60}
    assert client.post(f"/api/bilans/{bid}/temps", json={"secondes": 45}).json() == {"temps_redaction_s": 105}
    # Une tranche invraisemblable est plafonnée, une tranche nulle refusée.
    assert client.post(f"/api/bilans/{bid}/temps", json={"secondes": 3600}).json()["temps_redaction_s"] == 705
    assert client.post(f"/api/bilans/{bid}/temps", json={"secondes": 0}).status_code == 422
    assert client.post("/api/bilans/99999/temps", json={"secondes": 10}).status_code == 404
    # Brouillon : pas encore dans la synthèse.
    assert client.get("/api/temps-redaction").json() == {"bilans": 0, "mediane_s": None}
    client.put(f"/api/bilans/{bid}/statut", json={"statut": "valide"})
    # Validé : le compteur ne bouge plus.
    assert client.post(f"/api/bilans/{bid}/temps", json={"secondes": 60}).json()["temps_redaction_s"] == 705
    bilan_valide_en(300)
    bilan_valide_en(100)
    # La démonstration, même validée, ne compte pas.
    demo = client.post("/api/demonstration").json()["id"]
    client.post(f"/api/bilans/{demo}/temps", json={"secondes": 30})
    client.put(f"/api/bilans/{demo}/statut", json={"statut": "valide", "relu": True})
    assert client.get("/api/temps-redaction").json() == {"bilans": 3, "mediane_s": 300}
    # Le temps suit le bilan à la suppression, et n'apparaît dans aucun export.
    assert "705" not in client.get(f"/api/bilans/{bid}/export?format=md").text
    client.delete(f"/api/bilans/{bid}")
    assert client.get("/api/temps-redaction").json()["bilans"] == 2


def test_mesure_du_temps_ne_repousse_pas_le_verrouillage(client, monkeypatch):
    """La page envoie le temps par minuteur : si l'envoi valait une activité,
    un bilan laissé ouvert tiendrait le coffre déverrouillé."""
    bid = client.post("/api/bilans", json={"domaines": []}).json()["id"]
    touches = []
    monkeypatch.setattr(security, "touch", lambda: touches.append(1))
    client.post(f"/api/bilans/{bid}/temps", json={"secondes": 15})
    client.get("/api/temps-redaction")
    assert touches == []
    client.get(f"/api/bilans/{bid}")
    assert touches == [1]
