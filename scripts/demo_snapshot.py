#!/usr/bin/env python3
"""Fake data for the PILOT dashboard, so the template is developed against a demo artifact
("Cockpit pilot (démo)") and never against a real project's dashboard.

Usage:
  python3 scripts/demo_snapshot.py --out FILE        # the `snapshots/Jonas-Eve__pilot` document
  python3 scripts/demo_snapshot.py --dir DIR         # that document + a few run events, a design document, a wiki document, an architecture document and prototypes

Timestamps are relative to now, so re-run it to refresh the demo. Stdlib only.

The data covers every place of the board: a user flow and a feature to plan (UF-002, FEAT-010), an RFC with tickets ready, in progress, in review, blocked and failed
(RFC-001), a ticket that waits for another (TICKET-003), a technical RFC with no target (RFC-005), a user flow built and to verify (UF-003), a verified one (UF-004).
The runs cover every row of the cockpit's button table. Type an identity in "Mon identifiant GitHub" to see it from that person:
  alice  build/TICKET-002 and proto/itineraire her runs running, plan/FEAT-004 her question, technical-frame/77aa her gate, proto/alerte her answered run (the viewer's own runs: Ouvrir la session + Reprendre)
  bob    build/TICKET-004 his build at the final gate (the dossier), build/TICKET-005 his escalation, proto/vocal a coded wait on the design system
  carol  need/a1b2c3d4 her discussion, design-system/9f8e her run
  none   every run counts as someone else's (Reprendre alone), and a banner asks for an identity
accept/UF-003 is a CI run (Voir le run and Reprendre). proto/vocal resumes since the demo has a design system: delete design.json to see it greyed.
The alice, bob and carol sessions are fictitious: the buttons depend only on who started the run versus the identifier typed (the cockpit cannot know
whether a session still exists).
"""
import argparse
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pilot  # noqa: E402  (the steps of the workflows: the same function `pilot.py snapshot` uses)

REPO = "Jonas-Eve/pilot"


def iso(hours_ago=0.0):
    t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours_ago)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


# (id, title, status, rfc, depends_on)
TICKETS = [
    ("TICKET-001", "Modèle des contraintes du voyageur", "merged", "RFC-001", []),
    ("TICKET-002", "Calcul d'itinéraire sans escalier", "in_progress", "RFC-001", ["TICKET-001"]),
    ("TICKET-003", "Écran de choix des contraintes", "ready", "RFC-001", ["TICKET-002"]),
    ("TICKET-004", "Prise en compte des ascenseurs en panne", "in_review", "RFC-001", ["TICKET-001"]),
    ("TICKET-005", "Cache hors-ligne des itinéraires", "blocked", "RFC-001", ["TICKET-001"]),
    ("TICKET-006", "Export de l'itinéraire", "failed", "RFC-001", ["TICKET-001"]),
    ("TICKET-007", "Flux d'état des équipements", "merged", "RFC-002", []),
    ("TICKET-008", "Carte des équipements", "merged", "RFC-002", ["TICKET-007"]),
    ("TICKET-009", "Source des alertes ascenseur", "ready", "RFC-004", []),
    ("TICKET-010", "Notification d'une alerte", "ready", "RFC-004", ["TICKET-009"]),
    ("TICKET-011", "Journal des requêtes", "ready", "RFC-005", []),
    ("BUG-001", "Itinéraire : un escalier reste proposé", "ready", "RFC-001", []),
]


APPS = {"api": "api", "app": "app"}  # the demo overview's apps and their paths
RFC_APPS = {"RFC-001": ["api"], "RFC-003": ["app"], "RFC-004": ["api"]}  # the other RFCs concern the whole project


def ticket_app(ident):
    """The app of a demo ticket: the one its `allowed_files` fall in."""
    return "api" if ident.endswith(("1", "3", "5")) else "app"


def snapshot():
    runs = runs_in_progress()
    return {"repo": REPO, "at": iso(0.5), "source": "demo", "total": len(TICKETS), "truncated": False,
            "tickets": [{"id": i, "t": t, "status": s, "rfc": r, "depends_on": d, "apps": [ticket_app(i)]} for i, t, s, r, d in TICKETS],
            "runs": runs, "claims": [{"workflow": "build", "target": "TICKET-002", "branch": "pilot-claim/build/TICKET-002"}],
            "modules": {"wiki": True, "architecture": True, "dashboard": True, "design": True, "proto": True},
            "language": "fr", "gate": {"build": "features"}, "workflows": sorted(pilot.load_workflows()), "workflowSteps": pilot.workflow_steps(pilot.load_workflows()),
            "workflowPatterns": pilot.workflow_patterns(pilot.load_workflows())}


def runs_in_progress():
    """The `runs` of the snapshot: the unfinished runs of the demo events, as `pilot.py snapshot` reads them from the run branches."""
    out = []
    for d in live_documents().values():
        if d["kind"] != "run" or d["state"] == "done":
            continue
        row = {k: d[k] for k in ("run", "workflow", "target", "step", "state", "awaiting", "question", "card", "escalated", "branch", "reason", "at") if k in d}
        if d.get("loops"):
            row["loops"] = d["loops"]
        if d.get("session"):
            row["session"] = {k: d["session"].get(k) for k in ("kind", "who", "url", "started")}
        out.append(row)
    return sorted(out, key=lambda r: r["run"])


def live_documents():
    """The events a workflow would have pushed, as `events` documents (`pilot.py run`)."""
    def run(name, workflow, step, state, hours, action="advance:ok", loops=None, target=None, **extra):
        if extra.get("session"):
            extra["session"] = {**extra["session"], "started": iso(hours + 0.5)}
        out = {"kind": "run", "run": f"{workflow}/{name}", "workflow": workflow, "step": step, "state": state, "loops": loops or {}, "action": action,
               "by": "alice", "at": iso(hours), **extra}
        if target:
            out["target"] = target
        return out
    def session(who, kind="session", url="", answered_by=None):
        """What `run` events carry of the session on a run (kind, who, url, started): a web session of Claude Code, or a CI run (fictitious)."""
        out = {"kind": kind, "who": who, "url": url or f"https://claude.ai/code/session_demo{who}"}
        if answered_by:
            out["answered_by"] = answered_by
        return out
    runs = [
        # running: alice's live sessions (hers to open), bob's, carol's
        run("TICKET-002", "build", "implement", "running", 0.4, "start", target=["TICKET-002"], session=session("alice")),
        run("itineraire", "proto", "build", "running", 0.3, session=session("alice")),
        run("9f8e", "design-system", "build", "running", 0.6, loops={"check": 1}, session=session("carol")),
        # a question: alice's session still waits for her
        run("FEAT-004", "plan", "ask", "waiting-human", 0.8, "advance:blocked", loops={"check": 1}, target=["FEAT-004", "FEAT-005"],
            awaiting={"kind": "question", "step": "ask", "wait_id": "4"}, question="Découper par parcours (demander, suivre) ou par écran ? Le découpage par parcours livre plus tôt, par écran évite les doublons.",
            card={"kind": "choice", "point": "Découper par parcours ou par écran ?", "options": [{"label": "parcours", "effect": "livre plus tôt", "cost": "plus de dépendances"}, {"label": "écran", "effect": "évite les doublons", "cost": "livre plus tard"}], "recommendation": {"option": "parcours", "why": "le besoin est décrit par parcours"}},
            branch="pilot-run/plan/FEAT-004", session=session("alice")),
        # an escalation held by bob's session, a final gate of bob, a gate left by alice, a discussion in carol's session
        run("TICKET-005", "build", "check", "waiting-human", 0.5, "advance:fail", loops={"check": 2}, target=["TICKET-005"], escalated={"from": "check", "failures": 3},
            card={"kind": "escalation", "from": "check", "failures": 3, "problems": ["tests-failing: test_limit_zero"]}, session=session("bob")),
        run("TICKET-004", "build", "final-gate", "waiting-human", 1.2, "advance:ok", target=["TICKET-004"], awaiting={"kind": "gate", "step": "final-gate", "wait_id": "5"},
            card={"kind": "gate", "step": "final-gate", "title": "Final gate", "pr": 12, "assumptions": ["la limite s'applique après le tri"],
                  "choices": [{"result": "ok", "label": "validate", "note": False}, {"result": "reject:modification", "label": "modification", "to": "implement", "note": True}, {"result": "reject:review", "label": "review", "to": "extra-review", "note": True}],
                  "needs": ["REPORT: The dossier", "TICKET: The ticket and the PR's link"],
                  "changes": {"total": 14, "branch": "pilot-run/build/TICKET-004", "files": [{"path": "src/places.py", "status": "M"}, {"path": "tests/test_limit.py", "status": "A"}, {"path": "architecture/tickets/TICKET-004-limit.md", "status": "M", "title": "Limite du nombre de lieux"}]}, "dossier": {"Change": "Le CLI affiche au plus N lieux.", "Criteria": "FEAT-009#AC1 couvert par test_limit.", "Checks": "Tests, règles et CI verts.", "Assumptions": "La limite s'applique après le tri.", "Risks": "L'e2e n'a pas tourné sur les lieux sans coordonnées.", "PR": "#12"}},
            session=session("bob")),
        run("77aa", "technical-frame", "gate", "waiting-human", 2.6, "advance:ok", awaiting={"kind": "gate", "step": "gate", "wait_id": "6"}, session=session("alice")),
        run("a1b2c3d4", "need", "challenge", "waiting-human", 0.3, "advance:ok", awaiting={"kind": "discussion", "step": "challenge", "wait_id": "7"}, session=session("carol")),
        # an escalation with no session recorded (an inactive run), an answer recorded and the asking session still waiting, a coded wait, a CI run
        run("c0ffee01", "technical-frame", "check", "waiting-human", 1.0, "advance:fail", escalated={"from": "check", "failures": 3}),
        run("alerte", "proto", "ask", "answered", 1.5, "answer", branch="pilot-run/proto/alerte", session=session("alice", answered_by="carol")),
        run("vocal", "proto", "wait-design-system", "waiting", 0.2, "advance:ok", reason="design-system-missing", session=session("bob")),
        run("UF-003", "accept", "play", "running", 0.5, target=["UF-003"],
            session=session("github-actions", kind="ci", url="https://github.com/Jonas-Eve/pilot/actions/runs/123456")),
        # finished runs: no button
        run("relais", "proto", "end", "done", 29, "end", result="accepted", session=session("alice")),
        run("senior", "proto", "end", "done", 40, "end", result="accepted"),
        run("carte", "proto", "end", "done", 150, "end", result="accepted"),
        run("vocal-old", "proto", "end", "done", 260, "end", result="rejected"),
    ]
    return {"run-" + r["run"].replace("/", "__"): r for r in runs}


def demo_sections(x):
    """The sections `pilot.py wiki|arch snapshot` adds to an entry, made up from its title and description (the page's detail view shows them)."""
    d, t, i = x["description"] or x["title"], x["title"], x["id"]
    k = x["type"]
    if k == "FEAT":
        return {"Goal": [["G1", {"text": d}]], "Criteria": [["AC1", {"when": "la fonctionnalité est utilisée", "then": d, "by": "test"}],
                                                          ["AC2", {"when": "une contrainte n'est pas satisfaite", "then": "Le voyageur voit pourquoi, en texte.", "by": "judgment"}]]}
    if k == "UF":
        return {"Goal": [["G1", {"text": d}]], "Steps": [["S1", {"step": "Le voyageur ouvre le parcours", "result": "L'écran d'accueil du parcours s'affiche"}],
                                                       ["S2", {"step": "Il valide", "result": d}]]}
    if k == "PERSONA":
        return {"Profile": [["role", {"text": d}]], "Constraints": [["C1", {"text": "Cible de toucher d'au moins 44 px"}]]}
    if k == "VISION":
        return {"Intent": [["problem", {"text": "Voyager avec un handicap demande de tout vérifier à l'avance."}], ["value", {"text": d}],
                           ["non-goal", {"text": "Ne remplace pas le service du transporteur."}]]}
    if k == "RFC":
        return {"Decision": [["D1", {"text": d, "why": "Répond aux critères des cibles."}]], "Components": [["C1", {"text": "api/" + t.split()[0].lower()}], ["C2", {"text": "app/" + t.split()[0].lower()}]]}
    if k == "ADR":
        return {"Context": [["X1", {"text": "Le réseau est instable dans les gares."}]], "Decision": [["D1", {"text": d}]], "Rules": [["R1", {"text": "Aucune requête réseau au démarrage", "by": "rule"}]]}
    if k in ("TICKET", "BUG"):
        return {"Action": [["T1", {"text": t}]], "Covers": [["V1", {"ref": (x.get("rfc") or ["RFC-001"])[0] + "#C1"}]], "Exit": [["X1", {"text": "Les tests du ticket passent"}]]}
    return {"Body": [["B1", {"text": d}]]}


def wiki_document():
    """What `pilot.py wiki snapshot` writes: every entry of the wiki, with its links (a user flow's features and a persona's flows are derived by the page)."""
    def e(i, kind, title, desc, status="", **links):
        return {"id": i, "type": kind, "title": title, "description": desc, "status": status, "path": f"{kind.lower()}/{i}.md", **links}
    entries = [
        e("VISION", "VISION", "Vision", "Un compagnon de déplacement qui anticipe le trajet, vérifie les équipements et relaie vers un humain en cas d'imprévu."),
        e("PERSONA-001", "PERSONA", "Voyageur à mobilité réduite", "Se déplace en fauteuil ou avec une canne ; évite les escaliers et les quais sans ascenseur.", "active"),
        e("PERSONA-002", "PERSONA", "Aidant", "Accompagne un proche ; prépare et surveille le trajet à distance.", "active"),
        e("UF-001", "UF", "Planifier un trajet sans escalier", "Le voyageur indique ses contraintes et obtient un itinéraire vérifié.", "in_build", personas=["PERSONA-001", "PERSONA-002"]),
        e("FEAT-001", "FEAT", "Choisir ses contraintes", "Le voyageur coche escalier, ascenseur et distance maximale avant le calcul.", "in_build", userflow=["UF-001"]),
        e("FEAT-002", "FEAT", "Calculer l'itinéraire sans escalier", "L'itinéraire proposé ne comporte aucun escalier.", "in_build", userflow=["UF-001"]),
        e("FEAT-003", "FEAT", "Voir les alertes ascenseur", "Une alerte prévient d'un ascenseur en panne sur le trajet.", "specified", userflow=["UF-001"]),
        e("UF-002", "UF", "Demander de l'aide à un conseiller", "Le voyageur en difficulté joint un conseiller depuis l'application.", "specified", personas=["PERSONA-001"]),
        e("FEAT-004", "FEAT", "Relais humain", "Un bouton met le voyageur en relation avec un conseiller.", "specified", userflow=["UF-002"]),
        e("FEAT-005", "FEAT", "Historique des demandes", "Le voyageur retrouve ses demandes d'aide passées.", "specified", userflow=["UF-002"]),
        e("UF-003", "UF", "Suivre son trajet en temps réel", "Le voyageur voit l'état des équipements de son trajet.", "in_build", personas=["PERSONA-001"]),
        e("FEAT-006", "FEAT", "Carte des équipements", "Une carte montre ascenseurs et escaliers mécaniques avec leur état.", "in_build", userflow=["UF-003"]),
        e("FEAT-007", "FEAT", "Notifications de panne", "Le voyageur est prévenu d'une panne sur son trajet.", "in_build", userflow=["UF-003"]),
        e("UF-004", "UF", "Créer son profil", "Le voyageur décrit ses besoins une fois pour toutes.", "verified", personas=["PERSONA-001", "PERSONA-002"]),
        e("FEAT-008", "FEAT", "Profil senior", "Un profil agrandit les textes et simplifie les écrans.", "verified", userflow=["UF-004"]),
        e("FEAT-009", "FEAT", "Profil aidant", "L'aidant suit le trajet d'un proche.", "verified", userflow=["UF-004"]),
        e("FEAT-010", "FEAT", "Export du trajet en PDF", "Le voyageur télécharge son trajet pour l'imprimer.", "specified"),
        e("FEAT-011", "FEAT", "Mode sombre", "Un thème sombre pour les écrans.", "deprecated"),
    ]
    for x in entries:
        x["sections"] = demo_sections(x)
    return {"kind": "wiki", "repo": REPO, "at": iso(0.5), "total": len(entries), "truncated": False, "entries": entries}


def architecture_document():
    """What `pilot.py arch snapshot` writes: every entry of the architecture bundle, with its links (an RFC's tickets are derived by the page)."""
    def e(i, kind, title, desc, status="", **links):
        return {"id": i, "type": kind, "title": title, "description": desc, "status": status, "path": f"{kind.lower()}/{i}.md", **links}
    entries = [
        e("OVERVIEW", "OVERVIEW", "Vue d'ensemble", "Une API et une application mobile ; les équipements viennent des flux des exploitants."),
        e("RFC-001", "RFC", "Calcul d'itinéraire", "Un calcul d'itinéraire qui exclut les escaliers selon les contraintes du voyageur.", "in_build", targets=["UF-001"]),
        e("RFC-002", "RFC", "Carte temps réel des équipements", "Un flux d'état des équipements affiché sur une carte.", "in_build", targets=["UF-003"]),
        e("RFC-003", "RFC", "Profils voyageur", "Un profil stocké côté serveur et appliqué à l'interface.", "verified", targets=["UF-004"]),
        e("RFC-004", "RFC", "Alertes ascenseur", "Une source d'alertes et la notification d'une panne.", "specified", targets=["FEAT-003"]),
        e("RFC-005", "RFC", "Journalisation", "Journaliser les requêtes de l'API (besoin technique, sans parcours).", "specified"),
        e("ADR-001", "ADR", "Cartographie hors-ligne", "Les cartes sont embarquées dans l'application pour fonctionner sans réseau.", "accepted"),
        e("ADR-002", "ADR", "Flux en polling", "Les équipements sont lus par polling toutes les minutes.", "superseded"),
        e("ADR-003", "ADR", "Flux en push", "Les équipements arrivent en push ; remplace le polling.", "accepted", replaces=["ADR-002"]),
        e("RUNBOOK-001", "RUNBOOK", "Un flux d'équipements est muet", "Que faire quand un exploitant ne publie plus l'état de ses ascenseurs."),
    ] + [e(i, "BUG" if i.startswith("BUG") else "TICKET", t, "", s, rfc=[r], depends_on=d) for i, t, s, r, d in TICKETS]
    for x in entries:
        x["sections"] = demo_sections(x)
        if x["type"] in ("TICKET", "BUG"):
            x["allowed_files"] = [ticket_app(x["id"]) + "/**"]
            x["apps"] = [ticket_app(x["id"])]
        elif x["id"] in RFC_APPS:
            x["apps"] = RFC_APPS[x["id"]]
    return {"kind": "architecture", "repo": REPO, "at": iso(0.5), "total": len(entries), "truncated": False, "entries": entries, "apps": APPS}


def design_document():
    """The `design/Jonas-Eve__pilot` document a /pilot-design-system session would have written."""
    return {
        "kind": "design", "repo": REPO, "at": iso(5),
        "charter": {
            "name": "Cockpit pilot (démo)", "summary": "Un cockpit sobre et lisible, pensé pour voyager sans obstacle.",
            "colors": [{"name": "Cobalt", "hex": "#1747C9", "use": "Actions principales et liens"},
                       {"name": "Papier", "hex": "#F2F5F8", "use": "Fond de page"}],
            "voice": "Clair, direct et bienveillant. Jamais de jargon.",
            "rules": "Un seul bouton principal par écran. Pas de texte blanc sur fond clair.",
        },
        "colors": [{"name": "Fond", "light": "#F2F5F8", "dark": "#0E141B", "use": "Arrière-plan de page"},
                   {"name": "Action", "light": "#1747C9", "dark": "#7EA2FF", "use": "Boutons et liens"},
                   {"name": "Succès", "light": "#17803D", "dark": "#4CC27A", "use": "État validé"},
                   {"name": "Alerte", "light": "#B42318", "dark": "#FF8B7E", "use": "Erreur, équipement en panne"}],
        "type": {"family": "IBM Plex Sans", "scale": [
            {"name": "Titre", "size": 22, "weight": 600, "use": "Titre de page"},
            {"name": "Corps", "size": 14, "weight": 400, "use": "Texte courant"},
            {"name": "Note", "size": 12, "weight": 400, "use": "Aide et mentions"}]},
        "space": {"spacing": [{"name": "s", "value": "8px"}, {"name": "m", "value": "16px"}, {"name": "l", "value": "24px"}],
                  "radius": [{"name": "s", "value": "8px"}, {"name": "m", "value": "12px"}]},
        "components": [{"name": "Bouton", "description": "Action principale ou secondaire.",
                        "rules": "Cible d'au moins 44 px, libellé à l'infinitif.", "height": 70,
                        "preview": "<button style=\"min-height:44px;padding:0 16px;border:0;border-radius:var(--radius-s);background:var(--color-action);color:#fff;font:inherit\">Démarrer</button>"},
                       {"name": "Carte de trajet", "description": "Résume un itinéraire et son accessibilité.",
                        "rules": "L'accessibilité s'affiche en texte, jamais par la couleur seule.", "height": 110,
                        "preview": "<div style=\"border:1px solid var(--color-action);border-radius:var(--radius-m);padding:var(--space-m)\"><b>Gare du Nord → Châtelet</b><br>3 correspondances accessibles<br><span style=\"color:var(--color-succes)\">Ascenseurs en service</span></div>"}],
        "a11y": ["Contraste AA minimum (4,5:1) dans les deux thèmes.",
                 "Navigation complète au clavier, focus toujours visible.",
                 "Aucune information portée par la couleur seule."],
    }


PROTO_HTML = """<!doctype html><meta charset=utf8><title>Alerte ascenseur</title>
<style>body{margin:0;font:16px system-ui;background:#F2F5F8;color:#121C26;padding:16px}.card{background:#fff;border:1px solid #D5DDE5;border-radius:12px;padding:14px;max-width:420px}
button{min-height:44px;padding:0 16px;border:0;border-radius:8px;background:#1747C9;color:#fff;font:inherit;margin-top:10px}.ko{color:#B42318;font-weight:600}.ok{color:#17803D;font-weight:600}</style>
<div class=card><b>Gare du Nord → Châtelet</b><p id=s class=ko>Ascenseur du quai 4 en panne</p>
<p id=alt hidden>Itinéraire de remplacement : 2 correspondances, sans escalier. <span class=ok>Prévenu 3 min avant l'arrivée.</span></p>
<button id=b>Voir l'itinéraire de remplacement</button></div>
<script>document.getElementById("b").onclick=function(){document.getElementById("alt").hidden=false;this.hidden=true}</script>"""


PROTO_SENIOR = """<!doctype html><meta charset=utf8><title>Profil senior</title>
<style>body{margin:0;font:16px system-ui;background:#F2F5F8;color:#121C26;padding:16px}.card{background:#fff;border:1px solid #D5DDE5;border-radius:12px;padding:14px;max-width:420px}
body.big{font-size:22px}button{min-height:48px;padding:0 18px;border:0;border-radius:8px;background:#1747C9;color:#fff;font:inherit}</style>
<div class=card><b>Mon trajet</b><p>Prochain départ : 14h32, quai 2, sans escalier.</p><button id=b>Agrandir les textes</button></div>
<script>document.getElementById("b").onclick=function(){document.body.classList.toggle("big")}</script>"""




def small_mock(title, text, button, after):
    """A tiny interactive mockup, for the demo prototypes that have no hand-written one."""
    return ("<!doctype html><meta charset=utf8><title>" + title + "</title>"
            "<style>body{margin:0;font:16px system-ui;background:#F2F5F8;color:#121C26;padding:16px}.card{background:#fff;border:1px solid #D5DDE5;border-radius:12px;padding:14px;max-width:420px}"
            "button{min-height:44px;padding:0 16px;border:0;border-radius:8px;background:#1747C9;color:#fff;font:inherit;margin-top:10px}</style>"
            "<div class=card><b>" + title + "</b><p>" + text + "</p><p id=r hidden>" + after + "</p><button id=b>" + button + "</button></div>"
            "<script>document.getElementById('b').onclick=function(){document.getElementById('r').hidden=false;this.hidden=true}</script>")




def proto_documents():
    """The `protos` metadata documents and the `protoHtml` parts a /pilot-proto session would have written (a prototype is its run's name)."""
    def meta(n, title, **extra):
        return {"kind": "proto", "n": n, "repo": REPO, "title": title, "parts": 0, "at": iso(6), **extra}
    metas = {
        "proto-itineraire": meta("itineraire", "Itinéraire sans escalier : choisir ses contraintes", at=iso(2),
                                 brief="Tester un écran où le voyageur indique ses contraintes (escalier, ascenseur, distance) avant le calcul."),
        "proto-alerte": meta("alerte", "Alerte ascenseur en panne sur le trajet", parts=1, height=340, at=iso(5),
                             brief="Tester l'alerte et la proposition d'un itinéraire de remplacement quand un ascenseur est en panne."),
        "proto-relais": meta("relais", "Relais humain depuis l'application", parts=1, height=260, at=iso(30),
                             brief="Tester le bouton qui met le voyageur en relation avec un conseiller."),
        "proto-senior": meta("senior", "Profil voyageur senior", parts=1, height=300, at=iso(48),
                             brief="Tester un profil qui agrandit les textes et simplifie les écrans."),
        "proto-carte": meta("carte", "Carte des équipements en temps réel", parts=1, height=260, at=iso(200),
                            brief="Tester l'affichage en direct de l'état des ascenseurs sur une carte."),
        "proto-vocal-old": meta("vocal-old", "Assistant vocal de bout en bout", parts=1, height=260, at=iso(300),
                                brief="Tester un assistant vocal qui guide tout le trajet."),
    }
    parts = {"protoHtml-alerte-0": {"n": "alerte", "k": 0, "html": PROTO_HTML},
             "protoHtml-senior-0": {"n": "senior", "k": 0, "html": PROTO_SENIOR},
             "protoHtml-relais-0": {"n": "relais", "k": 0, "html": small_mock("Relais humain", "Besoin d'aide pendant le trajet ?", "Parler à un conseiller", "Un conseiller vous rappelle dans 2 minutes.")},
             "protoHtml-carte-0": {"n": "carte", "k": 0, "html": small_mock("Équipements en direct", "Ascenseur quai 4 : en panne. Ascenseur quai 2 : en service.", "Actualiser", "Mis à jour à l'instant.")},
             "protoHtml-vocal-old-0": {"n": "vocal-old", "k": 0, "html": small_mock("Assistant vocal", "Dites votre destination.", "Parler", "Destination comprise : Châtelet.")}}
    return {**metas, **parts}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--dir")
    args = ap.parse_args()
    if not args.out and not args.dir:
        ap.error("--out or --dir is required")
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(snapshot(), fh, ensure_ascii=False)
    if args.dir:
        os.makedirs(args.dir, exist_ok=True)
        docs = {"snapshot": snapshot(), "design": design_document(), "wiki": wiki_document(), "architecture": architecture_document(),
                **proto_documents(), **live_documents()}
        for name, doc in docs.items():
            with open(os.path.join(args.dir, name + ".json"), "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False)


if __name__ == "__main__":
    main()
