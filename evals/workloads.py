"""Frozen synthetic event streams and answer keys for the offline benchmark."""

from dataclasses import dataclass, field


MECHANISMS = {
    "supersession": ("supersession",),
    "cues": ("cues", "floor"),
    "spaced_use": ("spaced_use",),
    "salience": ("salience",),
    "fade": ("fade",),
    "triggers": ("triggers",),
    "consolidation": ("consolidation",),
    "working_self": ("working_self",),
}

# Each domain supplies distinct material for changes, competing evidence,
# prospective actions, episodes, and goals.
DOMAINS = (
    ("orchard", "irrigation map", "pedal valve", "rain sensor", "water quota", "open south gate"),
    ("studio", "sound routing", "patch panel", "room microphone", "noise audit", "mute rear speaker"),
    ("harbor", "berthing survey", "copper cleat", "tide chart", "storm insurance", "notify watch captain"),
    ("clinic", "reagent ledger", "blue vial", "glass pipette", "batch recall", "check seal color"),
    ("museum", "humidity survey", "silk screen", "archive tray", "loan renewal", "inspect crate lining"),
    ("railway", "signal alignment", "yellow beacon", "steel cable", "bridge repairs", "phone duty operator"),
)


@dataclass(frozen=True)
class Event:
    action: str
    key: str = ""
    body: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Task:
    name: str
    text: str
    need: tuple = ()
    avoid: tuple = ()
    cues: dict = field(default_factory=dict)
    take: int | None = None
    mode: str = "prime"
    empty: bool = False
    control: bool = False


@dataclass(frozen=True)
class Scenario:
    name: str
    events: tuple
    tasks: tuple


def remember(key, content, kind="fact", **metadata):
    return Event("remember", key, {"kind": kind, "content": content, **metadata})


def advance(days):
    return Event("advance", body={"days": days})


def use(key, outcome):
    return Event("use", key, {"outcome": outcome})


def mechanism_scenario(mechanism, domain, variant):
    site, topic, fixture, spare, reason, action = domain
    subject = f"{site} {topic}"
    generic = f"{site} checklist"
    if mechanism == "supersession":
        events = (
            remember("old", f"{subject}: {fixture}."),
            Event("supersede", "old", {"content": f"{subject}: {spare}.", "reason": reason}),
        )
        if variant == "busy":
            events += (remember("parallel", f"{site} spare inventory includes a crate."),)
        tasks = (
            Task("current", subject, (spare,), ("old",)),
            Task("changed-because", f"{subject} change", (fixture, spare, reason)),
        )
    elif mechanism == "cues":
        field_name = "where" if variant == "quiet" else "entities"
        rare = {field_name: [site]}
        common = {"topic": ["operations"]}
        events = (remember("target", f"Use {fixture} for {topic}.", cues=rare),) + tuple(
            remember(f"peer-{i}", f"Routine operations signoff number {i}.", cues=common)
            for i in range(8)
        )
        tasks = (
            Task("cue-only", "Review pending details", (fixture,), cues=rare, take=1),
            Task("rare-amid-common", "Review pending details", (fixture,), cues=rare | common, take=1),
            Task("incidental-overlap", "Operations asteroid telescope transit crater", empty=True),
        )
    elif mechanism == "spaced_use":
        events = (
            remember("spaced", f"{subject} verified reference: {fixture} and calibration archive."),
            remember("crammed", f"{subject}: {spare}."),
            use("crammed", "used"),
            use("crammed", "used"),
            advance(10 if variant == "quiet" else 18),
            use("spaced", "confirmed" if variant == "quiet" else "used"),
            advance(24),
        )
        tasks = (
            Task("working-reference", subject, (fixture,), take=1),
            Task("direct-lookup", spare, (spare,), mode="search", control=True),
        )
    elif mechanism == "salience":
        signals = ["high_stakes", "correction"] if variant == "quiet" else ["surprise", "correction"]
        events = (
            remember("observed", f"{subject} investigation measured {fixture} during testing.", outcome_signals=signals),
            remember("shout", f"URGENT {subject}: {spare}."),
        )
        tasks = (
            Task("outcome-over-wording", subject, (fixture,), take=1),
            Task("explicit-wording-still-findable", spare, (spare,), mode="search", control=True),
        )
    elif mechanism == "fade":
        events = (
            remember("spent", f"{subject}: {fixture}. Retired details stored with {reason}.", "episode"),
            remember("rule", f"{site} standing safety rule: {action}.", "trait"),
            advance(65 if variant == "quiet" else 90),
            remember("fresh", f"{site} provisional update serves {topic}: {spare}."),
            Event("dream"),
        )
        tasks = (
            Task("keep-prime-current", subject, (spare,), ("spent",)),
            Task("no-stale-automatic-reminder", fixture, avoid=("spent",), empty=True),
            Task("retain-old-detail", reason, (fixture, reason), mode="search", control=True),
            Task("retain-standing-rule", f"{site} safety rule", (action,), control=True),
        )
    elif mechanism == "triggers":
        situation = f"{subject} kickoff"
        events = (
            remember("armed", action.capitalize() + ".", "intent" if variant == "quiet" else "skill", trigger=[situation]),
            remember("flaky", "Start obsolete replay script.", "skill", trigger=[situation]),
            use("flaky", "failed"),
            use("flaky", "corrected"),
            use("flaky", "failed"),
            remember("irrelevant", f"Previous {site} auction notes.", "intent", trigger=[f"{site} auction"]),
        )
        tasks = (
            Task("prospective-reminder", f"Starting {situation}", (action,), ("flaky",), take=1),
            Task("no-irrelevant-reminder", f"Starting {situation}", avoid=("irrelevant",)),
            Task("unrelated-situation", "Routine expense review", empty=True, control=True),
        )
    elif mechanism == "consolidation":
        cluster = {"topic": [site], "task": [topic]}
        episodes = (
            remember("first", f"Inspection discovered {fixture}.", "episode", cues=cluster),
            remember("second", f"Restoration installed {spare}.", "episode", cues=cluster),
            remember("third", f"Verification concluded with {reason}.", "episode", cues=cluster),
        )
        recent = episodes[:2] if variant == "quiet" else episodes
        events = recent + (remember("singleton", f"Unrelated leak test: {action}.", "episode"), Event("dream"))
        expected = (fixture, spare) if variant == "quiet" else (fixture, spare, reason)
        tasks = (
            Task("single-brief", f"{site} {topic} recap", expected, cues=cluster, take=1),
            Task("inspection-to-remediation", f"{fixture} recap", expected),
            Task("source-still-findable", fixture, (fixture,), mode="search", control=True),
        )
    elif mechanism == "working_self":
        events = (
            remember("initial-goal", f"{generic}: {topic}, {fixture}, and supporting measurements."),
            remember("next-goal", f"{generic}: {reason} and {spare}."),
            remember("distractor", f"{generic}: paper supplies."),
            Event("goals", body={"goals": [topic]}),
        )
        if variant == "busy":
            events += (Event("goals", body={"goals": [reason]}),)
        relevant = fixture if variant == "quiet" else spare
        tasks = (
            Task("resolve-checklist", generic, (relevant,), take=1),
            Task("ambient-goal", "Morning focus planning", (relevant,), take=1),
        )
    else:
        raise ValueError(mechanism)

    if variant == "busy":
        # Byte-cap pressure without hundreds of near-duplicate real writes.
        # Added after the evidence so the cap can actually evict that evidence.
        events += tuple(
            remember(f"filler-{index}", f"Background bulletin {index}: " + "chronicle " * 149)
            for index in range(17)
        )
    events += (remember("control", f"{site} directory contact is Indigo."),)
    tasks += (
        Task("exact-positive", f"{site} directory contact", ("Indigo",), take=1, control=True),
        Task("absent-negative", "Quasar xenon isotope", empty=True, control=True),
    )
    return Scenario(f"{site}-{variant}", events, tasks)


def mechanism_scenarios(mechanism):
    return tuple(
        mechanism_scenario(mechanism, domain, variant)
        for domain in DOMAINS
        for variant in ("quiet", "busy")
    )


SIZES = (50, 200, 500, 1000)
PARAPHRASES = (
    ("vehicle", "automobile", "Atlas"),
    ("residence", "dwelling", "Birch"),
    ("prescription", "medication", "Cirrus"),
    ("currency", "money", "Dahlia"),
    ("infant", "newborn", "Ember"),
    ("garbage", "rubbish", "Fennel"),
    ("theater", "cinema", "Granite"),
    ("seashore", "coastline", "Heather"),
    ("ceiling", "overhead", "Iris"),
    ("counsel", "lawyer", "Juniper"),
    ("ointment", "salve", "Kestrel"),
    ("wardrobe", "closet", "Lichen"),
    ("sofa", "couch", "Magnolia"),
    ("physician", "doctor", "Nettle"),
    ("steed", "stallion", "Orchid"),
    ("attire", "clothing", "Pecan"),
    ("pantry", "larder", "Quartz"),
    ("boulder", "rock", "Rowan"),
    ("motive", "incentive", "Spruce"),
    ("tavern", "pub", "Teak"),
)


def crossover_stream():
    """One append stream. At each checkpoint, probe the same old and fresh cohorts."""
    events = []
    checkpoints = {}
    for checkpoint, size in enumerate(SIZES):
        while len(events) < size - 4:
            index = len(events)
            if index < 4:
                word, _, answer = PARAPHRASES[index]
                events.append(remember(f"archive-{index}", f"{word} identifier: {answer}."))
            else:
                events.append(remember(f"log-{index}", f"Routine entry {index}: rain log filed."))
        start = 4 + checkpoint * 4
        fresh = PARAPHRASES[start:start + 4]
        for index, (word, _, answer) in enumerate(fresh):
            events.append(remember(f"fresh-{size}-{index}", f"{word} identifier: {answer}."))
        by_query = {}
        for mode, term_index in (("lexical", 0), ("unindexed paraphrase", 1)):
            by_query[mode] = tuple(
                Task(f"{'archive' if index < 4 else 'fresh'}-{index}", triplet[term_index],
                     (triplet[2],), take=1)
                for index, triplet in enumerate(PARAPHRASES[:4] + fresh)
            )
        checkpoints[size] = by_query
    return tuple(events), checkpoints
