"""The registry of the code checks and of the wait conditions."""


# ---- the registry --------------------------------------------------------------------------------------
CHECKS = {}
NEEDS_GH = set()  # checks that read a ticket
CONDITIONS = {}  # condition id -> function(Ctx) -> problems: what a `wait` step's `condition` waits for ([] = met)


def check(cid, gh=False):
    def register(fn):
        CHECKS[cid] = fn
        if gh:
            NEEDS_GH.add(cid)
        return fn
    return register


def condition(cid):
    def register(fn):
        CONDITIONS[cid] = fn
        return fn
    return register
