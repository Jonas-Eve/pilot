#!/usr/bin/env python3
"""Fake data for the PILOT dashboard, so the template is developed against a demo artifact
("Cockpit pilot (démo)") and never against a real project's dashboard.

Usage:
  python3 scripts/demo_snapshot.py --dir DIR         # the `project` document, a `sync` event per change, a few run events, a design document, a wiki document, an architecture document and prototypes

Timestamps are relative to now, so re-run it to refresh the demo. Stdlib only.

The data covers every place of the board: a change to design (CHG-004), one being designed (CHG-003, its `tech` run asks a question), one ready (CHG-005), one in progress with
tickets merged, claimed and open (CHG-001), one in review (CHG-002), one blocked by another change (CHG-006); a capability built and to verify (equipment-tracking), a verified one (profile).
The runs cover every row of the cockpit's button table. Type an identity in "Mon identifiant GitHub" to see it from that person:
  alice  ticket/CHG-001/TCK-02 and proto/itineraire her runs running, tech/CHG-003 her question, tech/77aa her gate, proto/alerte her answered run (the viewer's own runs: Ouvrir la session + Reprendre)
  bob    build/CHG-002 his build at the final gate (the dossier), ticket/CHG-001/TCK-05 his escalation, proto/vocal a coded wait on a needed run
  carol  need/a1b2c3d4 her discussion, proto/9f8e her run
  none   every run counts as someone else's (Reprendre alone), and a banner asks for an identity
Every workflow has an example of each case beside those: running, a question, a gate, an escalation, a coded wait (build/ticket `wait-deps`, `join`), a finished run;
need also has a second set (write, ask, gate, check escalation, done). accept/equipment-tracking is a CI run (Voir le run and Reprendre).
The alice, bob and carol sessions are fictitious: the buttons depend only on who started the run versus the identifier typed (the cockpit cannot know
whether a session still exists).
"""
import argparse
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pilot  # noqa: E402  (the steps of the workflows: the same function `pilot.py backfill` uses)

REPO = "Jonas-Eve/pilot"


def iso(hours_ago=0.0):
    t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours_ago)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


# (id, title, status, depends_on, has_plan, targets, touched, [(ticket, title, kind, depends_on, state)])
CHANGES = [
    ("CHG-001", "Itinéraire sans escalier", "in_build", [], True, ["journey-planning"], ["journey-planning#R1", "journey-planning#R2", "journey-planning#R3"],
     [("TCK-01", "Modèle des contraintes du voyageur", "code", [], "merged"), ("TCK-02", "Calcul d'itinéraire sans escalier", "code", ["TCK-01"], "claimed"),
      ("TCK-03", "Écran de choix des contraintes", "code", ["TCK-02"], "open"), ("TCK-04", "Prise en compte des ascenseurs en panne", "code", ["TCK-01"], "claimed"),
      ("TCK-05", "Cache hors-ligne des itinéraires", "code", ["TCK-01"], "claimed"), ("TCK-06", "Parcours e2e : trajet sans escalier", "e2e", ["TCK-02"], "open")]),
    ("CHG-002", "Carte temps réel des équipements", "in_build", [], True, ["equipment-tracking"], ["equipment-tracking#R1", "equipment-tracking#R2"],
     [("TCK-01", "Flux d'état des équipements", "code", [], "merged"), ("TCK-02", "Carte des équipements", "code", ["TCK-01"], "merged")]),
    ("CHG-003", "Relais vers un conseiller", "approved", [], False, ["help-relay"], ["help-relay#R1", "help-relay#R2"], []),
    ("CHG-004", "Export du trajet en PDF", "approved", [], False, ["journey-planning", "pdf-export"], ["journey-planning#R4", "pdf-export#R1"], []),
    ("CHG-005", "Alertes ascenseur", "approved", [], True, ["equipment-tracking"], ["equipment-tracking#R3"],
     [("TCK-01", "Source des alertes ascenseur", "code", [], "open"), ("TCK-02", "Notification d'une alerte", "code", ["TCK-01"], "open")]),
    ("CHG-006", "Itinéraire : préférences enregistrées", "approved", ["CHG-001"], False, ["journey-planning", "profile"], ["journey-planning#R5"], []),
    ("CHG-008", "Trajet hors-ligne", "in_build", [], True, ["journey-planning"], ["journey-planning#R6"],
     [("TCK-01", "Stockage local des cartes", "code", [], "merged"), ("TCK-02", "Calcul sans réseau", "code", ["TCK-01"], "merged"),
      ("TCK-03", "Écran hors-ligne", "code", ["TCK-04"], "claimed"), ("TCK-04", "Synchronisation au retour du réseau", "code", ["TCK-02"], "claimed"),
      ("TCK-05", "Alerte de données anciennes", "code", ["TCK-02"], "open"), ("TCK-06", "Durée de garde des itinéraires", "code", ["TCK-02"], "claimed")]),
    ("CHG-009", "Partage du trajet avec un aidant", "approved", ["CHG-008"], True, ["profile"], ["profile#R3"],
     [("TCK-01", "Lien de partage", "code", [], "open")]),
    # no delta of the wiki (`skip_specs`): a technical change, here with its plan
    ("CHG-010", "Mise à jour du client HTTP", "approved", [], True, [], [],
     [("TCK-01", "Remplacer le client HTTP", "code", [], "open")]),
]


APPS = {"api": "api", "app": "app"}  # the demo overview's apps and their paths


def project_document():
    """The `project` document: the configuration `pilot.py` writes when it changes (`Machine.project_doc`)."""
    return {"kind": "project", "repo": REPO, "at": iso(0.5), "pilotVersion": "demo", "language": "fr",
            "modules": {"wiki": True, "architecture": True, "dashboard": True, "design": True, "proto": True},
            "gate": {"mode": "smart", "critical_paths": ["api/payments/**"]}, "workflows": sorted(pilot.load_workflows()),
            "workflowSteps": pilot.workflow_steps(pilot.load_workflows()), "workflowPatterns": pilot.workflow_patterns(pilot.load_workflows())}


def change_detail(title, touched, has_plan):
    """What `pilot.py`'s `change_detail` reads from a change folder, made up from the demo row."""
    reqs = [{"id": r, "op": "ADDED" if n else "MODIFIED", "name": f"{title} ({r.split('#')[1]})", "text": f"The system SHALL handle « {title.lower()} » for this traveller.",
             "scenarios": ["Nominal", "Équipement en panne"]} for n, r in enumerate(touched)]
    decisions = [{"id": "D1", "name": "Calcul côté serveur", "why": "Les données des équipements y sont déjà."},
                 {"id": "D2", "name": "Cache court", "why": "L'état d'un ascenseur change vite."}] if has_plan else []
    return {"intent": f"{title} : le voyageur en a besoin pour partir sans avoir à tout vérifier.", "vision": [], "requirements": reqs, "personas": [], "decisions": decisions}


def change_documents():
    """One `sync` event per open change (`pilot.py backfill`): its row, `touched` included, and its `change-detail` document."""
    out = {}
    for i, ti, s, d, hp, tg, to, tk in CHANGES:
        row = {"id": i, "kind": "functional" if tg else "technical", "status": s, "title": ti, "targets": tg, "has_plan": hp, "touched": to, "depends_on": d or None,
               "tickets": [{"id": k, "t": kt, "kind": kk, "depends_on": kd, "state": ks} for k, kt, kk, kd, ks in tk]}
        out["change-" + i] = {"kind": "change", "action": "sync", "at": iso(0.5), "change": row}
        out["change-detail-" + i] = {"kind": "change-detail", "id": i, "at": iso(0.5), "detail": change_detail(ti, to, hp)}
    return out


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
        run("CHG-001/TCK-02", "ticket", "implement", "running", 0.4, "start", target=["CHG-001/TCK-02"], session=session("alice")),
        run("itineraire", "proto", "build", "running", 0.3, session=session("alice")),
        run("9f8e", "proto", "design", "running", 0.6, loops={"check": 1}, session=session("carol")),
        # a question: alice's session still waits for her
        run("CHG-003", "tech", "ask-write", "waiting-human", 0.8, "advance:blocked", loops={"check": 1}, target=["CHG-003"],
            awaiting={"kind": "question", "step": "ask-write", "wait_id": "4"}, question="Découper par parcours (demander, suivre) ou par écran ? Le découpage par parcours livre plus tôt, par écran évite les doublons.",
            card={"kind": "yes-no", "point": "Faut-il découper par parcours plutôt que par écran ?", "options": [{"label": "yes"}, {"label": "no"}]},
            branch="pilot-run/tech/CHG-003", session=session("alice")),
        # an escalation held by bob's session, a final gate of bob, a gate left by alice, a discussion in carol's session
        run("CHG-001/TCK-05", "ticket", "check", "waiting-human", 0.5, "advance:fail", loops={"check": 2}, target=["CHG-001/TCK-05"], escalated={"from": "check", "failures": 3},
            card={"kind": "escalation", "from": "check", "failures": 3, "problems": ["tests-failing: test_limit_zero"]}, session=session("bob")),
        run("CHG-002", "build", "final-gate", "waiting-human", 1.2, "advance:ok", target=["CHG-002"], awaiting={"kind": "gate", "step": "final-gate", "wait_id": "5"},
            card={"kind": "gate", "step": "final-gate", "title": "Final gate", "pr": 12, "assumptions": ["la limite s'applique après le tri"], "adjustments": ["D1 : pagination côté serveur"],
                  "documents": [{"path": "changes/CHG-002/change.md", "text": "---\nid: CHG-002\n---\n\n## Why\nLimiter le nombre de lieux affichés.\n", "truncated": False},
                                {"path": "changes/CHG-002/plan.md", "text": "## Tickets\n### TCK-01 Limite\n", "truncated": False, "touches": ["TCK-01: api (src/**, tests/**)"]}],
                  "why": ["the run recorded an assumption a human should confirm", "a scenario is verified `BY judgment`: only a human can check it"],
                  "choices": [{"result": "ok", "label": "validate", "note": False}, {"result": "reject:modification", "label": "modification", "to": "implement", "note": True}, {"result": "reject:review", "label": "review", "to": "extra-review", "note": True}],
                  "needs": ["REPORT: The dossier", "TICKET: The ticket and the PR's link"],
                  "changes": {"total": 14, "branch": "pilot-run/build/CHG-002", "files": [{"path": "src/places.py", "status": "M"}, {"path": "tests/test_limit.py", "status": "A"}, {"path": "changes/CHG-002/plan.md", "status": "M", "title": "Limite du nombre de lieux"}]}, "dossier": {"Change": "Le CLI affiche au plus N lieux.", "Criteria": "limit-results#R1.1 couvert par test_limit.", "Checks": "Tests, règles et CI verts.", "Assumptions": "La limite s'applique après le tri.", "Risks": "L'e2e n'a pas tourné sur les lieux sans coordonnées.", "PR": "#12"}},
            session=session("bob")),
        run("77aa", "tech", "gate", "waiting-human", 2.6, "advance:ok", awaiting={"kind": "gate", "step": "gate", "wait_id": "6"}, session=session("alice")),
        run("a1b2c3d4", "need", "challenge", "waiting-human", 0.3, "advance:ok", awaiting={"kind": "discussion", "step": "challenge", "wait_id": "7"}, session=session("carol")),
        # an escalation with no session recorded (an inactive run), an answer recorded and the asking session still waiting, a coded wait, a CI run
        run("c0ffee01", "tech", "check", "waiting-human", 1.0, "advance:fail", escalated={"from": "check", "failures": 3}),
        run("alerte", "proto", "ask", "answered", 1.5, "answer", branch="pilot-run/proto/alerte", session=session("alice", answered_by="carol")),
        run("vocal", "proto", "build", "waiting", 0.2, "advance:ok", reason="needs", session=session("bob")),
        run("equipment-tracking", "accept", "run-ai", "running", 0.5, target=["equipment-tracking"],
            session=session("github-actions", kind="ci", url="https://github.com/Jonas-Eve/pilot/actions/runs/123456")),
        # the build of CHG-001 drives its tickets (one row on the cockpit), and a finished build keeps its row
        run("CHG-001", "build", "join", "waiting", 0.45, "advance:ok", target=["CHG-001"], reason="tickets-open", session=session("alice")),
        run("CHG-011", "build", "merge", "done", 3.0, "end", target=["CHG-011"], session=session("alice")),
        run("CHG-011/TCK-01", "ticket", "end", "done", 3.5, "end", target=["CHG-011/TCK-01"], session=session("alice")),
        # one example of each case for every workflow (running, question, gate, escalation, coded wait), beside the ones above
        run("CHG-004", "need", "write", "running", 0.2, session=session("bob")),
        run("e5f6a7b8", "need", "ask", "waiting-human", 0.7, "advance:blocked", awaiting={"kind": "question", "step": "ask", "wait_id": "8"},
            question="Le profil aidant doit-il voir le trajet du voyageur en temps réel ?",
            card={"kind": "yes-no", "point": "Le profil aidant voit-il le trajet en temps réel ?", "options": [{"label": "yes"}, {"label": "no"}]},
            session=session("carol")),
        run("d1e2f3a4", "need", "gate", "waiting-human", 1.4, "advance:ok", awaiting={"kind": "gate", "step": "gate", "wait_id": "9"}, session=session("alice")),
        run("CHG-008", "build", "join", "waiting", 0.4, "advance:ok", target=["CHG-008"], reason="tickets-open", session=session("alice")),
        run("CHG-009", "build", "wait-deps", "waiting", 0.9, "advance:ok", target=["CHG-009"], reason="depends-on-open", session=session("bob")),
        run("CHG-008/TCK-03", "ticket", "wait-deps", "waiting", 0.6, "advance:ok", target=["CHG-008/TCK-03"], reason="depends-on-open", session=session("bob")),
        run("CHG-008/TCK-04", "ticket", "ticket-gate", "waiting-human", 1.1, "advance:ok", target=["CHG-008/TCK-04"], awaiting={"kind": "gate", "step": "ticket-gate", "wait_id": "11"}, session=session("carol")),
        run("CHG-008/TCK-06", "ticket", "implement", "waiting-human", 0.5, "advance:blocked", target=["CHG-008/TCK-06"], awaiting={"kind": "question", "step": "ask", "wait_id": "12"},
            question="Le cache hors-ligne garde-t-il les itinéraires 24 h ou 7 jours ?", session=session("alice")),
        run("equipment-tracking-human", "accept", "run-human", "running", 0.3, target=["equipment-tracking"], session=session("carol")),
        run("profile", "accept", "gate", "waiting-human", 1.6, "advance:ok", target=["profile"], awaiting={"kind": "gate", "step": "gate", "wait_id": "13"}, session=session("bob")),
        run("help-relay", "accept", "ask", "waiting-human", 0.4, "advance:blocked", target=["help-relay"], awaiting={"kind": "question", "step": "ask", "wait_id": "14"},
            question="L'ascenseur du quai 4 est hors service : compte-t-il comme un échec du cas R1.2 ?", session=session("github-actions", kind="ci", url="https://github.com/Jonas-Eve/pilot/actions/runs/123457")),
        run("5b6c7d8e", "tech", "implement", "running", 0.35, session=session("alice")),
        run("9a8b7c6d", "proto", "gate-2", "waiting-human", 1.8, "advance:ok", awaiting={"kind": "gate", "step": "gate-2", "wait_id": "15"}, session=session("carol")),
        run("itineraire-2", "proto", "gate", "waiting-human", 1.3, "advance:ok", awaiting={"kind": "gate", "step": "gate", "wait_id": "16"}, session=session("alice")),
        run("f0e1d2c3", "need", "write", "running", 0.25, session=session("bob")),
        run("0a1b2c3d", "need", "ask", "waiting-human", 0.6, "advance:blocked", awaiting={"kind": "question", "step": "ask", "wait_id": "17"},
            question="La zone « paiement » fait-elle partie du périmètre à documenter ?", session=session("carol")),
        run("4d5e6f70", "need", "gate", "waiting-human", 2.2, "advance:ok", awaiting={"kind": "gate", "step": "gate", "wait_id": "18"}, session=session("alice")),
        run("81920a3b", "need", "check", "waiting-human", 1.0, "advance:fail", loops={"check": 2}, escalated={"from": "check", "failures": 3},
            card={"kind": "escalation", "from": "check", "failures": 3, "problems": ["ambiguous-word: « rapidement »"]}, session=session("bob")),
        run("c3d4e5f6", "need", "gate", "waiting-human", 1.7, "advance:ok", awaiting={"kind": "gate", "step": "gate", "wait_id": "19"}, card={"kind": "gate", "step": "gate", "judge": ["judge: q1 (un THEN ne montre rien) : « le trajet est pris en compte »"]}, session=session("alice")),
        # finished runs: no button
        run("relais", "proto", "end", "done", 29, "end", result="accepted", session=session("alice")),
        run("senior", "proto", "end", "done", 40, "end", result="accepted"),
        run("carte", "proto", "end", "done", 150, "end", result="accepted"),
        run("vocal-old", "proto", "end", "done", 260, "end", result="rejected"),
        run("CHG-000", "build", "merge", "done", 70, "end", target=["CHG-000"], result="merged", session=session("alice")),
        run("CHG-000/TCK-01", "ticket", "end", "done", 72, "end", target=["CHG-000/TCK-01"], result="merged", session=session("bob")),
        run("a0b1c2d3", "need", "end", "done", 75, "end", result="merged", session=session("carol")),
        run("profile-old", "accept", "end", "done", 90, "end", target=["profile"], result="verified", session=session("bob")),
        run("e7f8a9b0", "tech", "end", "done", 100, "end", result="merged", session=session("alice")),
        run("1c2d3e4f", "proto", "end", "done", 110, "end", result="merged", session=session("carol")),
        run("5a6b7c8d", "need", "end", "done", 120, "end", result="merged", session=session("bob")),
    ]
    return {"run-" + r["run"].replace("/", "__"): r for r in runs}


# (capability, title, description, [(requirement, name, [scenario ids])], verified requirement ids)
CAPABILITIES = [
    ("journey-planning", "Planifier un trajet sans escalier", "Le voyageur indique ses contraintes et obtient un itinéraire vérifié.",
     [("R1", "Choisir ses contraintes", ["R1.1", "R1.2"]), ("R2", "Calculer un itinéraire sans escalier", ["R2.1"]), ("R3", "Voir pourquoi une contrainte échoue", ["R3.1"])], []),
    ("equipment-tracking", "Suivre l'état des équipements", "Le voyageur voit l'état des ascenseurs de son trajet.",
     [("R1", "Voir la carte des équipements", ["R1.1"]), ("R2", "Être prévenu d'une panne", ["R2.1", "R2.2"])], ["R1"]),
    ("profile", "Créer son profil", "Le voyageur décrit ses besoins une fois pour toutes.",
     [("R1", "Profil senior", ["R1.1"]), ("R2", "Profil aidant", ["R2.1"])], ["R1", "R2"]),
    ("help-relay", "Demander de l'aide à un conseiller", "Le voyageur en difficulté joint un conseiller depuis l'application.",
     [("R1", "Joindre un conseiller", ["R1.1"])], []),
]


def capability_sections(req):
    return {"Requirements": [{"type": "Requirement", "id": r, "name": n, "fields": {}, "children": s, "prose": "The system SHALL " + n[0].lower() + n[1:] + "."} for r, n, s in req]}


def wiki_document():
    """What `pilot.py wiki snapshot` writes: every entry of the wiki (the vision, the personas, one row per capability with the ids of its verified requirements)."""
    def e(i, type_, title, desc, path, **extra):
        return {"id": i, "type": type_, "title": title, "description": desc, "path": path, **extra}
    entries = [
        e("VISION", "VISION", "Vision", "Un compagnon de déplacement qui anticipe le trajet, vérifie les équipements et relaie vers un humain en cas d'imprévu.", "wiki/VISION.md",
          sections={"Problem": [{"type": "", "id": "", "name": "", "fields": {}, "children": [], "prose": "Voyager avec un handicap demande de tout vérifier à l'avance."}],
                    "Value": [{"type": "", "id": "", "name": "", "fields": {}, "children": [], "prose": "Un trajet sûr, sans devoir tout vérifier soi-même."}]}),
        e("personas", "PERSONAS", "Personas", "Le voyageur à mobilité réduite et l'aidant.", "wiki/personas.md",
          sections={"Personas": [{"type": "Persona", "id": "P1", "name": "Voyageur à mobilité réduite", "fields": {}, "children": []}, {"type": "Persona", "id": "P2", "name": "Aidant", "fields": {}, "children": []}]}),
    ]
    for cap, title, desc, req, ok in CAPABILITIES:
        entries.append(e(cap, "CAPABILITY", title, desc, f"wiki/{cap}.md", verified=ok, sections=capability_sections(req)))
    return {"kind": "wiki", "repo": REPO, "at": iso(0.5), "total": len(entries), "truncated": False, "entries": entries}


def architecture_document():
    """What `pilot.py arch snapshot` writes: the overview, the design system, the guidelines, the components and the runbooks."""
    def e(i, type_, title, desc, path, **extra):
        return {"id": i, "type": type_, "title": title, "description": desc, "path": path, **extra}
    entries = [
        e("OVERVIEW", "OVERVIEW", "Vue d'ensemble", "Une API et une application mobile ; les équipements viennent des flux des exploitants.", "architecture/OVERVIEW.md"),
        e("design-system", "DESIGN", "Design system", "Couleurs, typographie et composants de l'application.", "design/design-system.md"),
        e("offline-maps", "GUIDELINE", "Cartographie hors-ligne", "Les cartes sont embarquées dans l'application pour fonctionner sans réseau.", "architecture/guidelines/offline-maps.md", kind="guideline",
          sections={"Decision": [{"type": "Decision", "id": "D1", "name": "Cartes embarquées", "fields": {"why": "Le réseau est instable dans les gares."}, "children": []}],
                    "Rules": [{"type": "Rule", "id": "R1", "name": "Aucune requête réseau au démarrage", "fields": {"by": "rule"}, "children": []}]}),
        e("equipment-feed", "GUIDELINE", "Flux d'équipements en push", "Les équipements arrivent en push.", "architecture/guidelines/equipment-feed.md", kind="guideline"),
        e("feed-adapter", "GUIDELINE", "Adaptateur de flux", "Comment brancher le flux d'un nouvel exploitant.", "architecture/guidelines/feed-adapter.md", kind="component"),
        e("silent-feed", "RUNBOOK", "Un flux d'équipements est muet", "Que faire quand un exploitant ne publie plus l'état de ses ascenseurs.", "architecture/guidelines/silent-feed.md", kind="runbook"),
    ]
    for entry in entries:
        entry.setdefault("sections", {"Content": [{"type": "", "id": "", "name": "", "fields": {}, "children": [], "prose": entry["description"]}]})
    return {"kind": "architecture", "repo": REPO, "at": iso(0.5), "total": len(entries), "truncated": False, "entries": entries, "apps": APPS}


def design_document():
    """The `design/Jonas-Eve__pilot` document a /pilot-proto --edit session would have written."""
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
    ap.add_argument("--dir", required=True)
    args = ap.parse_args()
    os.makedirs(args.dir, exist_ok=True)
    docs = {"project": project_document(), "design": design_document(), "wiki": wiki_document(), "architecture": architecture_document(),
            **proto_documents(), **change_documents(), **live_documents()}
    for name, doc in docs.items():
        with open(os.path.join(args.dir, name + ".json"), "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)


if __name__ == "__main__":
    main()
