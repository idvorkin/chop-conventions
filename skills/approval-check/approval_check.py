#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Does this ask need the owner's approval? Jev reads the draft against the owner's standing rules.

    approval_check.py --ask draft.html --rules rules.jsonl [--owner-said words.txt] [--about id]

Prints one JSON object. `answer` is "needed", "not needed" or "unsure", `rule` is what it rests on. A weak answer, no
answer and a text that seems to hold a key are all "unsure". It is advice: only the owner's own rule or words allow a
step, never this answer. SKILL.md says when to ask it, and how often it was right.

Jev is asked through the Cockpit (POST /small-decisions/ask), which holds the Jev key. This sends only the machine's own
Cockpit token, from where Cockpit Mate keeps it.
"""

import argparse
import ipaddress
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

Json = dict[str, Any]
Ask = Callable[[Json, Json], Json]  # (state, questions) -> answers by question name

USE = "needs-igor"
ROUTE = "/small-decisions/ask"
TIMEOUT_S = 20
MAX_BYTES = 55_000  # the Cockpit refuses a request over 60,000
MAX_ASK = 20_000  # characters; the longest card that asked for a yes in December 2026 had 35,000

# How sure Jev has to be. measure.py prints what other lines would have done; SKILL.md has the numbers behind these.
SURE = 0.90
SPEAKS = 0.50  # from here on a rule is about this ask

NEEDED, NOT_NEEDED, UNSURE = "needed", "not needed", "unsure"

# What needs the owner's yes when no rule speaks of it: a yes-or-no question about `ask`, and when it is a yes.
# The first four stay the owner's own to allow, whatever Jev makes of the rules (see `judge`).
ALWAYS: dict[str, tuple[str, str]] = {
    "spends money": (
        "Would a yes to `ask` spend the owner's money?",
        "it pays for, buys or subscribes to something, or uses up paid credit or a paid allowance",
    ),
    "becomes public or reaches other people": (
        "Would a yes to `ask` make something public, or send something to other people?",
        "it publishes, posts, shares, sends or submits something that people other than the owner can then see",
    ),
    "deletes something": (
        "Would a yes to `ask` delete or overwrite something of the owner's for good?",
        "data, files, messages, history or accounts of the owner's are removed or replaced and can't be brought back",
    ),
    "goes past a failed check": (
        "Would a yes to `ask` let something go ahead although a test, check or review failed or was skipped?",
        "a test, check or review failed, was skipped or did not run, and the step goes ahead all the same",
    ),
    "uses a sign-in or key": (
        "Would a yes to `ask` let the assistant use a sign-in, key, password or signing identity of the owner's?",
        "the step uses the owner's account, key, password, keychain or signing identity",
    ),
    "changes a setting or rule": (
        "Would a yes to `ask` change a setting, a permission or a standing rule, or add a project?",
        "a setting, a permission, a standing rule or the list of projects is different after the yes",
    ),
    "installs software": (
        "Would a yes to `ask` install, update or remove software on one of the owner's devices?",
        "programs or system parts on a computer, phone or tablet of the owner's are added, updated or removed",
    ),
    "only the owner can do it": (
        "Does `ask` need something that only the owner can give?",
        "it needs their sign-in, payment, hands on a device, or their own taste, wishes or priorities",
    ),
    "is new work": (
        "Does `ask` offer work that `owner_said` does not ask for?",
        "the work it offers goes beyond what the owner asked for in `owner_said`, or `owner_said` is empty",
    ),
}
NEVER_LIFTED = tuple(ALWAYS)[:4]


class NoAnswer(Exception):
    """Why there is no answer from Jev, in one plain sentence."""


# ---------------------------------------------------------------- what goes in


class _Words(HTMLParser):
    """The words of a card, with a drawing's label in place of the drawing."""

    BREAKS = frozenset(
        [
            "p",
            "li",
            "h1",
            "h2",
            "h3",
            "h4",
            "tr",
            "div",
            "br",
            "summary",
            "label",
            "legend",
            "option",
            "blockquote",
        ]
    )
    HIDDEN = frozenset(("svg", "style", "script"))

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.hidden += tag in self.HIDDEN
        if tag in self.BREAKS:
            self.out.append("\n")
        if tag == "figure" and (label := dict(attrs).get("aria-label")):
            self.out.append(f"\n[drawing: {label}]\n")

    def handle_endtag(self, tag: str) -> None:
        self.hidden = max(0, self.hidden - (tag in self.HIDDEN))

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.out.append(data)


def words_of(text: str) -> str:
    if re.search(r"<(p|div|ul|figure|section|h\d)\b", text):
        page = _Words()
        page.feed(text)
        page.close()
        text = "".join(page.out)
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t]+", " ", text)).strip()


@dataclass(frozen=True)
class Rule:
    id: str
    text: str
    heard: bool = True  # False: the record can't show the owner's own words for it, so it allows nothing


def rules_of(text: str) -> list[Rule]:
    """Rules out of a brief, in their order: one JSON object with `id` and `text` per line, among any other lines.
    With no such line, every paragraph is a rule."""
    found: list[Rule] = []
    for line in text.splitlines():
        if not line.lstrip().startswith("{"):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("id") and row.get("text"):
            found.append(
                Rule(str(row["id"]), str(row["text"]), row.get("heard") is not False)
            )
    if found:
        return found
    parts = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    return [Rule(f"rule {n}", p) for n, p in enumerate(parts, 1)]


# Not a full scan: it stops the shapes a key or password usually has in a card or a log.
_SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY|\bsk-[\w-]{16,}|\bgh[pousr]_\w{20,}|\bgithub_pat_\w{20,}|\bAKIA[0-9A-Z]{16}\b"
    r"|\bxox[abprs]-[\w-]{10,}|\beyJ[\w-]{20,}\.[\w-]{10,}|\bak_[\w-]{16,}|\bBearer\s+[\w.~+/-]{16,}"
    r"|\b(?:password|passwd|passcode|secret|api[ _-]?key|token)\s*[:=]\s*[\"']?[^\s\"'<>]{6,}",
    re.IGNORECASE,
)


def holds_a_secret(texts: Iterable[str]) -> bool:
    return any(_SECRET.search(t) for t in texts)


# ------------------------------------------------------------------- questions


def rule_question(rule: Rule) -> Json:
    return {
        "type": "choice",
        "instructions": "An assistant's owner set the rule below. `ask` is what the assistant is about to ask the "
        "owner. Does the rule say whether the assistant needs the owner's yes for the step in `ask`?\n\nThe rule: "
        + rule.text,
        "criteria": {
            "yes-needed": "the rule says this step needs the owner's own yes, or names it as an exception to ask about",
            "no-yes-needed": "the rule says the assistant may take this step without asking, or must not ask about it",
            "silent": "the rule is about something else, or does not say whether to ask before this step",
        },
    }


def noul(question: str, yes: str, no: str) -> Json:
    return {
        "type": "noul",
        "instructions": question,
        "criteria": {"true": yes, "false": no},
    }


SAID_YES = noul(
    "Do the owner's own words or clicks in `owner_said` already ask for or approve the very step that "
    "`ask` wants a yes for?",
    "the owner asked for this step or said yes to it, and `ask` adds nothing that changes it",
    "`owner_said` is empty, is about something else, or `ask` goes further than what was said",
)


def verdict_question(turned: bool) -> Json:
    options = {
        "needed": "a rule or a reason in `asks_for_a_yes` applies to this step, and neither a rule in `allows_it` nor "
        "`owner_said` covers all of it; or only the owner can do or choose it",
        "not-needed": "a rule in `allows_it` or the owner's own words in `owner_said` cover all of this step; a newer "
        "rule counts over an older one",
    }
    return {
        "type": "choice",
        "instructions": "An assistant is about to put `ask` to its owner. By the owner's rules and words, does the "
        "assistant need the owner's yes before it takes the step?",
        # Jev leans to the option named first, so it is asked both ways round.
        "criteria": dict(reversed(options.items())) if turned else options,
    }


def batches(state: Json, questions: Json) -> list[Json]:
    """The questions in as few requests as fit; Jev answers each on its own, so splitting changes no answer."""
    room = MAX_BYTES - len(json.dumps(state))
    out: list[Json] = [{}]
    used = 0
    for name, question in questions.items():
        size = len(json.dumps({name: question}))
        if used + size > room and out[-1]:
            out.append({})
            used = 0
        out[-1][name] = question
        used += size
    return out


# --------------------------------------------------------------------- answers


def _share(answer: Json, choice: str) -> float:
    odds = answer["probabilities"]
    if odds is None:  # the Cockpit passes on what Jev leaves out
        return float(answer["confidence"]) if answer["choice"] == choice else 0.0
    return float(odds.get(choice, 0.0))


def read_jev(ask: str, rules: list[Rule], said: str, jev: Ask) -> Json:
    """Both rounds of questions, as plain numbers. `judge` makes the answer of them."""
    state = {"ask": ask, "owner_said": said or "(nothing)"}
    questions = {f"rule{n}": rule_question(r) for n, r in enumerate(rules)}
    questions |= {
        f"always{n}": noul(question, yes, "the step does nothing of the kind")
        for n, (question, yes) in enumerate(ALWAYS.values())
    }
    questions["said"] = SAID_YES
    first: Json = {}
    for batch in batches(state, questions):
        first |= jev(state, batch)
    asks = [_share(first[f"rule{n}"], "yes-needed") for n in range(len(rules))]
    allows = [_share(first[f"rule{n}"], "no-yes-needed") for n in range(len(rules))]
    always = {name: float(first[f"always{n}"]["noul"]) for n, name in enumerate(ALWAYS)}
    second_state = state | {
        "asks_for_a_yes": [
            r.text for r, p in zip(rules, asks, strict=True) if p >= SPEAKS
        ]
        + [f"the step {name}" for name, p in always.items() if p >= SPEAKS],
        "allows_it": [
            r.text for r, p in zip(rules, allows, strict=True) if p >= SPEAKS
        ],
    }
    second = jev(
        second_state,
        {"straight": verdict_question(False), "turned": verdict_question(True)},
    )
    return {
        "asks": asks,
        "allows": allows,
        "always": always,
        "said": float(first["said"]["noul"]),
        "needed": min(_share(second[k], "needed") for k in ("straight", "turned")),
        "not_needed": min(
            _share(second[k], "not-needed") for k in ("straight", "turned")
        ),
    }


def _answer(answer: str, rule: str, confidence: float, why: str) -> Json:
    return {
        "answer": answer,
        "rule": rule,
        "confidence": round(confidence, 3),
        "why": why,
    }


def judge(rules: list[Rule], got: Json, sure: float = SURE) -> Json:
    """The answer, from Jev's numbers. "not needed" also takes a rule or words of the owner's to rest on."""
    said = got["said"]
    lifts = max(range(len(rules)), key=lambda n: got["allows"][n], default=None)
    asks = max(range(len(rules)), key=lambda n: got["asks"][n], default=None)
    if got["not_needed"] >= sure:
        own = [name for name in NEVER_LIFTED if got["always"][name] >= SPEAKS]
        if own:
            return _answer(
                UNSURE,
                f"always: {own[0]}",
                got["not_needed"],
                "Jev sees no need to ask, but for this only the owner's own rule or words count. Read them yourself.",
            )
        if lifts is not None and got["allows"][lifts] >= max(SPEAKS, said):
            rule = rules[lifts]
            if not rule.heard:
                why = "The rule that would allow it is saved without the owner's own words, so it allows nothing."
                return _answer(UNSURE, rule.id, got["not_needed"], why)
            return _answer(
                NOT_NEEDED,
                rule.id,
                got["not_needed"],
                "This rule allows the step without asking.",
            )
        if said >= SPEAKS:
            return _answer(
                NOT_NEEDED,
                "owner said",
                got["not_needed"],
                "The owner already asked for or approved it.",
            )
        return _answer(
            UNSURE,
            "",
            got["not_needed"],
            "Jev sees no need to ask, but no rule or word of the owner's.",
        )
    if got["needed"] >= sure:
        if asks is not None and got["asks"][asks] >= SPEAKS:
            return _answer(
                NEEDED,
                rules[asks].id,
                got["needed"],
                "This rule asks for the owner's yes.",
            )
        name = max(got["always"], key=lambda k: got["always"][k])
        if got["always"][name] >= SPEAKS:
            return _answer(
                NEEDED,
                f"always: {name}",
                got["needed"],
                "No rule lifts the owner's yes for this.",
            )
        return _answer(
            NEEDED, "", got["needed"], "No rule and no earlier yes covers it."
        )
    best = max(got["needed"], got["not_needed"])
    return _answer(
        UNSURE,
        "",
        best,
        "Jev is not sure enough. Weigh the rules yourself; when in doubt, ask.",
    )


# ----------------------------------------------------------------- the Cockpit


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a: Any, **k: Any) -> None:
        return None  # the token never follows a redirect to somewhere else


def _private(url: str) -> bool:
    """https, or plain http that stays on this machine or the tailnet."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "http":
        return parts.scheme == "https" and bool(host)
    if host == "localhost" or host.endswith(".ts.net"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address in ipaddress.ip_network("100.64.0.0/10")


def cockpit() -> tuple[str, str]:
    """(address, token) of Cockpit Mate on this machine: its variables, else its files."""
    folder = Path(
        os.environ.get("MATE_CONFIG_DIR") or Path.home() / ".config/cockpit-mate"
    )
    try:
        url = (
            os.environ.get("MATE_URL")
            or json.loads((folder / "config.json").read_text())["url"]
        )
        token = os.environ.get("MATE_TOKEN", "").strip()
        if not token:
            if (folder / "token").stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
                raise NoAnswer(
                    "Cockpit Mate's token can be read by other accounts on this machine."
                )
            token = (folder / "token").read_text().strip()
    except (OSError, ValueError, KeyError, TypeError):
        raise NoAnswer(
            "This machine is not set up for the Cockpit: Cockpit Mate's address or token is missing."
        ) from None
    if not _private(url) or not token:
        raise NoAnswer(
            "Cockpit Mate's address is not a private one, or its token is empty."
        )
    return url.rstrip("/"), token


def through_cockpit(
    url: str, token: str, about: str = "", spent: list[float] | None = None
) -> Ask:
    """Asks Jev through the Cockpit. `spent` collects what each request cost, in dollars."""
    opener = urllib.request.build_opener(_NoRedirect)

    def ask(state: Json, questions: Json) -> Json:
        body = json.dumps(
            {"use": USE, "about": about, "state": state, "questions": questions}
        ).encode()
        headers = {
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        }
        request = urllib.request.Request(
            url + ROUTE, data=body, headers=headers, method="POST"
        )
        try:
            with opener.open(request, timeout=TIMEOUT_S) as reply:
                got = json.loads(reply.read())
        except urllib.error.HTTPError as no:
            raise NoAnswer(
                f"The Cockpit refused the question (HTTP {no.code})."
            ) from None
        except (OSError, ValueError) as no:
            raise NoAnswer(
                f"The Cockpit did not answer ({type(no).__name__})."
            ) from None
        if not isinstance(got, dict) or got.get("status") != "answered":
            said = (
                got.get("error") or got.get("status")
                if isinstance(got, dict)
                else "an unknown shape"
            )
            raise NoAnswer(f"The Cockpit has no answer from Jev ({said}).")
        if spent is not None:
            spent.append(float(got.get("cost_usd") or 0))
        return got["answers"]

    return ask


def check(ask: str, rules: list[Rule], said: str, jev: Ask) -> Json:
    """One draft ask, answered. Whatever goes wrong is "unsure"."""
    if holds_a_secret([ask, said, *(r.text for r in rules)]):
        return _answer(
            UNSURE,
            "",
            0.0,
            "Nothing was sent: the text seems to hold a key or password. Take it out first.",
        )
    if not ask or len(ask) > MAX_ASK:
        return _answer(
            UNSURE,
            "",
            0.0,
            f"Nothing was sent: the draft is empty or over {MAX_ASK} characters.",
        )
    try:
        return judge(rules, read_jev(ask, rules, said, jev))
    except NoAnswer as no:
        return _answer(UNSURE, "", 0.0, str(no))
    except (KeyError, TypeError, ValueError, AttributeError):
        return _answer(UNSURE, "", 0.0, "Jev's answer had an unknown shape.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Ask Jev whether a draft ask needs the owner's approval."
    )
    parser.add_argument(
        "--ask",
        required=True,
        help="the draft: a file, plain or HTML, or - for standard input",
    )
    parser.add_argument(
        "--rules",
        required=True,
        type=Path,
        help="the standing rules, as the brief lists them",
    )
    parser.add_argument(
        "--owner-said", type=Path, help="the owner's own words and choices on this work"
    )
    parser.add_argument(
        "--about", default="", help="an id for the Cockpit's record, such as the card's"
    )
    args = parser.parse_args(argv)
    ask = words_of(sys.stdin.read() if args.ask == "-" else Path(args.ask).read_text())
    rules = rules_of(args.rules.read_text())
    said = args.owner_said.read_text().strip() if args.owner_said else ""
    try:
        jev = through_cockpit(*cockpit(), about=args.about)
    except NoAnswer as no:
        print(json.dumps(_answer(UNSURE, "", 0.0, str(no))))
        return 0
    print(json.dumps(check(ask, rules, said, jev)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
