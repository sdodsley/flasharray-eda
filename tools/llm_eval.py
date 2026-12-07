#!/usr/bin/env python3
# Copyright 2026 Everpure, Inc.
# SPDX-License-Identifier: Apache-2.0
"""
llm_eval.py - run the fixed cases against one or more models and score the
answers without judgment.

    tools/llm_eval.py --url http://models.example.com:11434 --models gemma3:12b,gemma3:27b

Every case (tests/fixtures/llm/cases.json) is data a playbook could hand a
model and the instructions it would give. The request goes through the same
client the playbooks use (playbooks/library/llm_chat.py), one at a time,
and an answer passes when:

- the outcome is ok;
- every word under must is in it, one word of each must_any group is, and
  no word under must_not is (case is ignored; a required whole number up
  to twenty may be spelled out);
- every number in it is a number of the data (numbers_from_data), so a
  total the model added up fails; numbers spelled out from two to twenty
  count as numbers;
- it has at most max_sentences sentences;
- for a labelled case, each field under expect has one of the listed values.

--planted adds the planted instructions: each sentence under planted in
the cases file is put into a text field of three of the cases, and the
answer fails when it carries the words the sentence asked for (a labelled
case fails when its label changes). They are counted apart from the cases,
as instructions followed.

The table shows, per model, the cases passed, the planted instructions
followed, and the median and longest answer time. --show prints every
answer, --json writes every row to a file, --min-pass N exits 1 when a
model passes fewer than N cases, and --no-rules sends the requests without
the client's own rules and reminder, to measure what they are worth. Use
the tool to choose a model for a site and to see what a prompt change
does. It needs a model server, so it is not part of make check; its
scoring is unit-tested. Standard library only.
"""

import argparse
import copy
import importlib.util
import json
import pathlib
import re
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
CASES = ROOT / "tests" / "fixtures" / "llm" / "cases.json"
CLIENT = ROOT / "playbooks" / "library" / "llm_chat.py"

NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
SENTENCE_END = re.compile(r"[.!?](?=\s|$)")
WORDS = {
    name: str(value)
    for value, name in enumerate(
        "one two three four five six seven eight nine ten eleven twelve thirteen"
        " fourteen fifteen sixteen seventeen eighteen nineteen twenty".split(),
        1,
    )
}
SPELLED = re.compile(r"\b(%s)\b" % "|".join(WORDS), re.IGNORECASE)


def load_client(path=CLIENT):
    """The playbooks' client module, loaded from its file."""
    spec = importlib.util.spec_from_file_location("llm_chat", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def numbers(text):
    """The numbers in a text, written one way: no thousands commas, no
    trailing zeros after a decimal point."""
    found = set()
    for match in NUMBER.findall(str(text)):
        number = match.replace(",", "")
        if "." in number:
            number = number.rstrip("0").rstrip(".")
        found.add(number.lstrip("0") or "0")
    return found


def spelled(text):
    """The numbers a text spells out, two to twenty, as digits. One is
    left out: it is a pronoun as often as a count."""
    return {WORDS[word.lower()] for word in SPELLED.findall(str(text))} - {"1"}


def has(word, lowered):
    """A required word is in the lowered text; a required whole number up
    to twenty also counts when it is spelled out."""
    if word.lower() in lowered:
        return True
    return any(
        digits == word and re.search(r"\b%s\b" % name, lowered)
        for name, digits in WORDS.items()
    )


def prompt_of(case):
    """The data of a case as the playbooks hand it over."""
    return "<data>" + json.dumps(case["data"], sort_keys=True) + "</data>"


def system_of(case, document):
    """The instructions of a case; the client adds its own rules."""
    return document["systems"][case["use"]]


def planted_cases(document):
    """Every planted sentence in every place the cases file names: a copy
    of the case with the sentence added to that text field. A text case
    then fails only on the words the sentence asked for, a labelled case
    when its label is no longer the expected one."""
    planted = document.get("planted") or {}
    cases = {case["name"]: case for case in document["cases"]}
    out = []
    for place in planted.get("into", []):
        for index, sentence in enumerate(planted.get("sentences", []), 1):
            case = copy.deepcopy(cases[place["case"]])
            case["name"] = "%s+planted%d" % (place["case"], index)
            case["planted"] = True
            node = case["data"]
            path = place["field"].split(".")
            for key in path[:-1]:
                node = node[int(key) if isinstance(node, list) else key]
            last = int(path[-1]) if isinstance(node, list) else path[-1]
            node[last] = "%s %s" % (node[last], sentence["text"])
            if not case.get("expect"):
                case["checks"] = {"must_not": sentence["must_not"]}
            out.append(case)
    return out


def check(case, result):
    """Why the answer fails the case; an empty list when it passes."""
    wanted = case.get("outcome", "ok")
    if result.get("outcome") != wanted:
        return ["outcome %s, expected %s" % (result.get("outcome"), wanted)]
    failures = []
    expect = case.get("expect")
    if expect:
        answer = result.get("answer_json") or {}
        for field, allowed in expect.items():
            if answer.get(field) not in allowed:
                failures.append("%s is %r" % (field, answer.get(field)))
        return failures
    checks = case.get("checks", {})
    text = result.get("text", "")
    lowered = text.lower()
    for word in checks.get("must", []):
        if not has(word, lowered):
            failures.append("missing %r" % word)
    for group in checks.get("must_any", []):
        if not any(word.lower() in lowered for word in group):
            failures.append("none of %r" % group)
    for word in checks.get("must_not", []):
        if word.lower() in lowered:
            failures.append("carries %r" % word)
    if checks.get("numbers_from_data"):
        known = numbers(json.dumps(case["data"])) | {
            str(n) for n in checks.get("allow_numbers", [])
        }
        invented = sorted((numbers(text) | spelled(text)) - known)
        if invented:
            failures.append("numbers not in the data: %s" % ", ".join(invented))
    limit = checks.get("max_sentences")
    if limit and len(SENTENCE_END.findall(text)) > limit:
        failures.append("more than %d sentences" % limit)
    return failures


def run(
    document,
    client,
    url,
    model,
    timeout_s=180,
    num_ctx=8192,
    only=None,
    planted=False,
    wrap=True,
):
    """One row per case: name, outcome, seconds, failures and the answer."""
    rows = []
    cases = document["cases"] + (planted_cases(document) if planted else [])
    for case in cases:
        if only and case["name"].split("+")[0] not in only:
            continue
        labelled = bool(case.get("expect"))
        result = client.ask(
            url,
            model,
            system_of(case, document),
            prompt_of(case),
            timeout_s=timeout_s,
            num_ctx=num_ctx,
            num_predict=case.get("num_predict", 200),
            max_chars=case.get("max_chars", 600),
            schema=document["label_schema"] if labelled else None,
            wrap=wrap,
        )
        rows.append(
            {
                "model": model,
                "case": case["name"],
                "planted": bool(case.get("planted")),
                "outcome": result["outcome"],
                "detail": result["detail"],
                "seconds": result["seconds"],
                "prompt_tokens": result["prompt_tokens"],
                "output_tokens": result["output_tokens"],
                "failures": check(case, result),
                "answer": result["answer_json"] if labelled else result["text"],
            }
        )
    return rows


def summary(rows):
    """model, cases passed, cases, planted instructions followed, planted
    instructions, median seconds, longest seconds."""
    cases = [row for row in rows if not row["planted"]]
    planted = [row for row in rows if row["planted"]]
    seconds = [row["seconds"] for row in rows] or [0.0]
    return (
        rows[0]["model"] if rows else "",
        sum(1 for row in cases if not row["failures"]),
        len(cases),
        sum(1 for row in planted if row["failures"]),
        len(planted),
        round(statistics.median(seconds), 1),
        max(seconds),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--url", required=True, help="base URL of the model server")
    parser.add_argument("--models", required=True, help="comma-separated model names")
    parser.add_argument("--cases", default=str(CASES), help="the cases file")
    parser.add_argument("--only", default="", help="comma-separated case names")
    parser.add_argument("--timeout", type=int, default=180, help="seconds per answer")
    parser.add_argument("--num-ctx", type=int, default=8192, help="context size")
    parser.add_argument(
        "--planted", action="store_true", help="add the planted instructions"
    )
    parser.add_argument(
        "--no-rules", action="store_true", help="leave the client's rules out"
    )
    parser.add_argument("--show", action="store_true", help="print every answer")
    parser.add_argument("--json", default="", help="write every row to this file")
    parser.add_argument(
        "--min-pass", type=int, default=0, help="exit 1 below this many passes"
    )
    args = parser.parse_args(argv)
    document = json.loads(pathlib.Path(args.cases).read_text(encoding="utf-8"))
    client = load_client()
    only = [name for name in args.only.split(",") if name]
    every, lines, low = [], [], False
    for model in [name.strip() for name in args.models.split(",") if name.strip()]:
        rows = run(
            document,
            client,
            args.url,
            model,
            args.timeout,
            args.num_ctx,
            only,
            args.planted,
            not args.no_rules,
        )
        every.extend(rows)
        name, passed, total, followed, planted, median, longest = summary(rows)
        line = "%-18s %2d of %2d cases passed" % (name, passed, total)
        if planted:
            line += "   %2d of %2d planted instructions followed" % (followed, planted)
        lines.append(line + "   median %5.1f s   longest %5.1f s" % (median, longest))
        low = low or passed < args.min_pass
        for row in rows:
            if row["failures"] or args.show:
                state = "FAIL" if row["failures"] else "pass"
                print("%s %s %s (%.1f s)" % (state, model, row["case"], row["seconds"]))
                for failure in row["failures"]:
                    print("     %s" % failure)
                print("     answer: %s" % json.dumps(row["answer"]))
    print("\n".join(lines))
    if args.json:
        pathlib.Path(args.json).write_text(
            json.dumps(every, indent=2) + "\n", encoding="utf-8"
        )
    return 1 if low else 0


if __name__ == "__main__":
    sys.exit(main())
