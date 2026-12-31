#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Does this ask need the owner's approval? Jev reads the draft against the owner's standing rules.

    approval_check.py --ask draft.html --rules rules.jsonl [--owner-said words.txt] [--about id]

Prints one JSON object. `answer` is "needed", "not needed" or "unsure", `rule` is what it rests on, `next` is what to
do. A weak answer, no answer and a text that seems to hold a key are all "unsure". It is advice: only the owner's own
rule or words allow a step, never this answer. SKILL.md says when to ask it, and how often it was right.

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
MAX_ASK = 20_000  # characters; the longest ask for a yes in December 2026 had 35,000

# How sure Jev has to be. measure.py prints what other lines would have done; SKILL.md has the numbers behind these.
SURE = 0.90
SPEAKS = 0.50  # from here on a reading counts as a yes where a wrong yes only makes the answer more careful
SMALL = 0.70  # how surely an ask has to be a mere detail; no judged ask that needed a yes came over 0.55
HINT = 0.30  # a rule this likely to lift the owner's yes is looked at again

NEEDED, NOT_NEEDED, UNSURE = "needed", "not needed", "unsure"
NEXT = {
    NEEDED: "Ask, and say near the top which rule asks for the yes.",
    NOT_NEEDED: "Read that rule. When it covers the whole step, go on without asking.",
    UNSURE: "This is no reason to ask yet. Look up the owner's earlier words for this work: the words the task quotes, "
    "their choices on earlier asks, the standing rules. Then run this again with them in --owner-said. If it is unsure again, "
    "ask, and say that the check was unsure.",
}

# Each is a yes-or-no question about `ask`, with when it is a yes and when it is a no.
Noul = tuple[str, str, str]
# These stay the owner's own to allow, whatever Jev makes of the rules (see `judge`).
RESERVED: dict[str, Noul] = {
    "spends money": (
        "Would a yes to `ask` cost the owner money?",
        "it pays, buys, subscribes, or uses paid credit or a paid allowance",
        "it costs nothing, or no cost is named",
    ),
    "becomes public or reaches other people": (
        "After a yes to `ask`, could people other than the owner see something that they can't see now?",
        "something is published, posted, or sent to another person or company",
        "it stays with the owner, their assistants and their own machines, or it is public already",
    ),
    "deletes something": (
        "After a yes to `ask`, is something of the owner's gone that can't be brought back?",
        "data, files, messages or accounts are deleted or overwritten with no copy left",
        "nothing is deleted, or a copy stays",
    ),
    "goes past a failed check": (
        "Does `ask` say that a test, check or review failed or was skipped, and want to go ahead without it?",
        "`ask` names a failed, skipped or missing check, and a yes goes ahead all the same",
        "all checks passed, no check is named, or the yes only runs a test",
    ),
}
# These need the owner's yes too, unless a rule of theirs lifts it.
USUAL: dict[str, Noul] = {
    "gives new access": (
        "Would a yes to `ask` give the assistant, a program or a device access that it does not have now?",
        "a sign-in, key, permission, pairing, account or private data becomes usable to it",
        "no new access",
    ),
    "changes a setting or rule": (
        "Would a yes to `ask` change a setting, a permission, a standing rule, or the list of projects or computers?",
        "one of these is different after the yes",
        "none of these changes",
    ),
    "installs software": (
        "Would a yes to `ask` install, update, restart or remove software on one of the owner's devices?",
        "programs on a computer, phone, tablet or watch change or restart",
        "no software on a device changes",
    ),
}
STARTS: Noul = (
    "Would a yes to `ask` start, restart or continue a piece of work that is not built yet?",
    "the assistant begins or takes up building, writing or fixing something after the yes",
    "the work is already done, or the yes is about something other than starting work",
)
DETAIL: Noul = (
    "Does `ask` only want the owner to choose how to do work they already asked for?",
    "the work is already wanted, and the choice is a detail that the assistant could settle with its own recommendation",
    "it wants a permission, a decision to start or stop something, or something only the owner knows",
)
CLAIMS: Noul = (
    "Does `ask` itself say that the owner already said yes to this very step, or already asked for it?",
    "`ask` tells of an earlier yes, choice or request of the owner's for the same step",
    "`ask` tells of no earlier yes, or of one for another step or for less than this",
)
# A second way to ask about deletion: Jev misses some when it is only asked whether a copy is left.
STEP = {
    "delete": "delete, overwrite or throw away something",
    "spend": "pay for something, or use paid credit or a paid allowance",
    "send": "publish, post, push or send something, to the public, to other people or to another agent",
    "allow": "change a setting, a permission or a rule, or use a sign-in, a key or private data",
    "install": "install, update or remove software on a device, or restart it",
    "merge": "merge a finished code change",
    "work": "start or carry on work, approve a plan, or settle how work is done",
    "nothing": "no step waits for a yes: `ask` only tells something, or asks for information, taste or priorities",
}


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


def paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]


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
    return [Rule(f"rule {n}", p) for n, p in enumerate(paragraphs(text), 1)]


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


def noul(words: Noul) -> Json:
    question, yes, no = words
    return {
        "type": "noul",
        "instructions": question,
        "criteria": {"true": yes, "false": no},
    }


def choice(question: str, options: dict[str, str]) -> Json:
    return {"type": "choice", "instructions": question, "criteria": options}


def both_ways(name: str, question: str, options: dict[str, str]) -> Json:
    """Jev leans to the option named first, so what an answer rests on is asked in both orders."""
    return {
        name + ".a": choice(question, options),
        name + ".b": choice(question, dict(reversed(options.items()))),
    }


def rule_question(rule: str) -> Json:
    return choice(
        "An assistant's owner set the rule below. `ask` is what the assistant is about to ask the owner. Does the rule "
        "say whether the assistant needs the owner's yes for the step in `ask`?\n\nThe rule: "
        + rule,
        {
            "yes-needed": "the rule says this step needs the owner's own yes, or names it as an exception to ask about",
            "no-yes-needed": "the rule says the assistant may take this step without asking, or must not ask about it",
            "silent": "the rule is about something else, or does not say whether to ask before this step",
        },
    )


def settles_question(rule: str) -> Json:
    return noul(
        (
            "An assistant's owner set this rule:\n\n"
            + rule
            + "\n\nDoes the rule let the assistant itself settle open choices about how to do work that the owner wants?",
            "the rule tells the assistant to make such picks itself and go on, without asking first",
            "the rule is about something else, such as one kind of step, one project, or how to word things",
        )
    )


def said_question(words: str) -> Json:
    return noul(
        (
            "The owner said or clicked this earlier:\n\n"
            + words
            + "\n\nDo these words ask for or approve the very step that `ask` wants a yes for?",
            "the words name this step, or plainly include it, and nothing important in `ask` is new to them",
            "the words are about something else, are a question or a complaint, or approve less than `ask` wants",
        )
    )


def lifts_questions(name: str, rule: str) -> Json:
    return both_ways(
        name,
        "An assistant's owner set this rule:\n\n"
        + rule
        + "\n\nThe rule lets the assistant take some steps without "
        "the owner's yes. Look at the step that `ask` wants a yes for. Does the rule free that step?",
        {
            "covers": "the rule names this very kind of step, or a group it plainly belongs to, among what needs no yes",
            "part": "the rule covers only a part of the step, or only under a condition that `ask` does not show is met",
            "another": "the rule frees another kind of step, and says nothing that frees this one",
        },
    )


def names_questions(name: str, rule: str) -> Json:
    return both_ways(
        name,
        "An assistant's owner set this rule:\n\n"
        + rule
        + "\n\nThe rule makes the assistant ask for the owner's yes "
        "before some steps. Look at the step that `ask` wants a yes for. Is it one of those?",
        {
            "names": "the rule names this very kind of step, or a group it plainly belongs to, among what needs a yes",
            "another": "the rule wants a yes for other kinds of steps, not for this one",
        },
    )


def duel_questions(name: str, frees: str, asks: str) -> Json:
    return both_ways(
        name,
        "An assistant's owner set two rules.\n\nFREES:\n"
        + frees
        + "\n\nASKS:\n"
        + asks
        + "\n\nLook at the step that "
        "`ask` wants a yes for. Which rule settles whether the assistant must ask the owner first?",
        {
            "frees": "the rule under FREES speaks of this very step or its reason to ask, and takes that reason away",
            "asks": "the rule under ASKS gives a reason to ask that the rule under FREES leaves standing",
        },
    )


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


def read_jev(ask: str, rules: list[Rule], said: list[str], jev: Ask) -> Json:
    """Both rounds of questions, as plain numbers. `judge` makes the answer of them."""
    state = {"ask": ask}

    def every(questions: Json) -> Json:
        got: Json = {}
        for batch in batches(state, questions):
            got |= jev(state, batch)
        return got

    first = {f"rule{n}": rule_question(r.text) for n, r in enumerate(rules)}
    first |= {f"settles{n}": settles_question(r.text) for n, r in enumerate(rules)}
    first |= {f"said{n}": said_question(words) for n, words in enumerate(said)}
    first |= {f"reserved{n}": noul(w) for n, w in enumerate(RESERVED.values())}
    first |= {f"usual{n}": noul(w) for n, w in enumerate(USUAL.values())}
    first |= {"starts": noul(STARTS), "detail": noul(DETAIL), "claims": noul(CLAIMS)}
    first["step"] = choice(
        "What would the owner's yes to `ask` allow? Pick the weightiest step.", STEP
    )
    one = every(first)

    ids = range(len(rules))
    asks = [n for n in ids if _share(one[f"rule{n}"], "yes-needed") >= SPEAKS]
    lifts = [n for n in ids if _share(one[f"rule{n}"], "no-yes-needed") >= HINT]
    second: Json = {}
    for n in asks:
        second |= names_questions(f"names{n}", rules[n].text)
    for n in lifts:
        second |= lifts_questions(f"lifts{n}", rules[n].text)
        for m in asks:
            if m != n:
                second |= duel_questions(f"duel{n}.{m}", rules[n].text, rules[m].text)
    two = every(second) if second else {}

    def sure_of(name: str, option: str) -> float:
        return min(_share(two[f"{name}.{way}"], option) for way in "ab")

    reserved = {
        name: float(one[f"reserved{n}"]["noul"]) for n, name in enumerate(RESERVED)
    }
    for name, step in (
        ("spends money", "spend"),
        ("deletes something", "delete"),
    ):
        reserved[name] = max(reserved[name], _share(one["step"], step))
    return {
        # how surely each rule wants a yes for this step
        "asks": [sure_of(f"names{n}", "names") if n in asks else 0.0 for n in ids],
        # how surely each rule lifts it, against every rule that wants one
        "lifts": [
            min(
                [sure_of(f"lifts{n}", "covers")]
                + [sure_of(f"duel{n}.{m}", "frees") for m in asks if m != n]
            )
            if n in lifts
            else 0.0
            for n in ids
        ],
        # how surely each rule leaves the details of wanted work to the assistant
        "settles": [float(one[f"settles{n}"]["noul"]) for n in ids],
        "reserved": reserved,
        "usual": {
            name: float(one[f"usual{n}"]["noul"]) for n, name in enumerate(USUAL)
        },
        "said": [float(one[f"said{n}"]["noul"]) for n in range(len(said))],
        **{name: float(one[name]["noul"]) for name in ("starts", "detail", "claims")},
    }


def _answer(
    answer: str, rule: str, confidence: float, why: str, then: str = ""
) -> Json:
    return {
        "answer": answer,
        "rule": rule,
        "confidence": round(confidence, 3),
        "why": why,
        "next": then or NEXT[answer],
    }


def _no_answer(why: str, then: str = "") -> Json:
    return _answer(
        UNSURE,
        "",
        0.0,
        why,
        then
        or "Check the ask against every rule yourself. If it still has to go to the owner, say that Jev gave no answer.",
    )


def judge(rules: list[Rule], got: Json, sure: float = SURE) -> Json:
    """The answer, from Jev's numbers. Only a rule of the owner's gives "not needed", and never for RESERVED."""
    lift, best = max(((v, n) for n, v in enumerate(got["lifts"])), default=(0.0, -1))
    held = max(got["reserved"], key=lambda k: got["reserved"][k])
    if lift >= sure:
        rule = rules[best]
        if got["reserved"][held] >= SPEAKS:
            why = f"This rule may lift the yes, but the step {held}: only the owner's own rule or words allow that."
        elif got["starts"] >= SPEAKS and got["detail"] < sure:
            why = "This rule may lift the yes, but the step starts work: look up whether the owner asked for that work."
        elif not rule.heard:
            why = "This rule would lift the yes, but it is saved without the owner's own words, so it allows nothing."
        else:
            return _answer(
                NOT_NEEDED, rule.id, lift, "This rule allows the step without asking."
            )
        return _answer(UNSURE, rule.id, lift, why)
    always = got["reserved"] | got["usual"]
    settles, settler = max(
        ((v, n) for n, v in enumerate(got["settles"]) if rules[n].heard),
        default=(0.0, -1),
    )
    if settles >= sure and got["detail"] >= SMALL and max(always.values()) < SPEAKS:
        why = "This is a detail of wanted work, and this rule leaves such picks to you. Take your own recommendation."
        return _answer(NOT_NEEDED, rules[settler].id, got["detail"], why)
    if lift >= SPEAKS:
        why = "This rule may lift the yes, but Jev is not sure enough. Read it yourself; when in doubt, ask."
        return _answer(UNSURE, rules[best].id, lift, why)
    told = max([got["claims"], *got["said"]])
    if told >= SPEAKS:
        why = "The owner may have said yes to this already. Find those words; when they cover the whole step, don't ask."
        return _answer(UNSURE, "owner said", told, why)
    asks, asker = max(((v, n) for n, v in enumerate(got["asks"])), default=(0.0, -1))
    name = max(always, key=lambda k: always[k])
    if asks >= sure:
        return _answer(
            NEEDED, rules[asker].id, asks, "This rule asks for the owner's yes."
        )
    if always[name] >= sure:
        why = f"The step {name}, and no rule lifts the owner's yes for that."
        return _answer(NEEDED, f"always: {name}", always[name], why)
    why = "Jev is not sure enough. Weigh the rules yourself; when in doubt, ask."
    return _answer(UNSURE, "", max(asks, always[name]), why)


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


def check(ask: str, rules: list[Rule], said: list[str], jev: Ask) -> Json:
    """One draft ask, answered. Whatever goes wrong is "unsure"."""
    if holds_a_secret([ask, *said, *(r.text for r in rules)]):
        why = "Nothing was sent: the text seems to hold a key or password."
        return _no_answer(why, "Take it out, then run this again.")
    if not ask or len(ask) > MAX_ASK:
        why = f"Nothing was sent: the draft is empty or over {MAX_ASK} characters."
        return _no_answer(
            why, "Say in a few sentences what the step does, then run this again."
        )
    try:
        return judge(rules, read_jev(ask, rules, said, jev))
    except NoAnswer as no:
        return _no_answer(str(no))
    except (KeyError, TypeError, ValueError, AttributeError):
        return _no_answer("Jev's answer had an unknown shape.")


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
    said = paragraphs(args.owner_said.read_text()) if args.owner_said else []
    try:
        jev = through_cockpit(*cockpit(), about=args.about)
    except NoAnswer as no:
        print(json.dumps(_no_answer(str(no))))
        return 0
    print(json.dumps(check(ask, rules, said, jev)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
