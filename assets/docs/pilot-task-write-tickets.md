# PILOT task — Write the tickets of a plan

Injected by the `tickets` step of the plan workflow into the `pilot-techlead` persona's `Agent` call, after the gate validated the design.

You receive the validated RFCs, the targeted features (their criteria), the ADRs whose `applies_to` meets the likely files, the code structure and the direction. Write one file per ticket in format `ticket`, at `architecture/tickets/TICKET-<nnn>-<keywords>.md` (`nnn`: the next free number, `python3 .pilot/pilot.py arch next-id TICKET`), status `ready`.

Do:
- A ticket is a coherent division of an RFC with one goal that can be merged alone; its size follows its goal. Never split to make tickets look small, never merge two goals to make one large.
- `rfc`: the RFC it implements. `Covers`: one line per element of the RFC it realizes (`RFC-001#C1`, `#K1`, `#S1`) and per criterion it satisfies (`FEAT-001#AC1`). Every element and every criterion is covered by at least one ticket.
- `allowed_files`: the paths or globs the ticket may change, read from the code, never empty, within the apps the RFC's `apps` names (none named: any app). Two tickets whose files overlap are linked by `depends_on`, or share a `shared_locks` entry; never leave both parallel.
- `depends_on`: only a real order (a contract another ticket creates); never a cycle. A functional link between two features that a rule states gives a dependency between their tickets.
- `Action` T1: what is implemented, in a sentence. `Exit` X…: conditions that decide the ticket is done: technical, observable, including the e2e outcome where a criterion needs it.
- A new ticket for an evolution; a `merged` or purged ticket is never reused.
- Challenge the RFC against the real code: a decision the code contradicts is returned to the architect as a defect with the path, not rewritten.

Never: write code; invent a path or a criterion; put a design decision in a ticket; restate what the human already answered.
