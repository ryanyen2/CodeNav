from __future__ import annotations

from codoc.loops.lint import checked, comments, cut_reasons, faults

CITED = "[Splits each expense by weight](codoc:t/ledger.py::Ledger.balances)."


def test_faults_name_what_the_guide_forbids_in_prose_and_nothing_in_a_table():
    ops = [{"kind": "add_node", "title": "Ledger", "description":
            "The module essentially keeps expenses — and the docstring says so.\n\n"
            f"- {CITED}\n- Rounds to **cents**.\n\n| a | b |\n|---|---|\n| 1 | 2 |"},
           {"kind": "amend", "feature_id": "f1", "blocks": [{"id": "f1.2", "text": f"- {CITED}"}, {"id": "f1.3", "delete": True}]},
           {"kind": "note", "feature_id": "f1", "id": "f1.2", "text": "Half a cent rounds up."}]
    got = faults(ops)
    assert [f.split("” ", 1)[1] for f in got] == [
        "cites no code",
        "opens with “The module”: start with what happens",
        "uses the filler word “essentially”",
        "has a dash",
        "names where it came from (“docstring”)",
        "cites no code",
        "has bold",
    ]
    assert faults([{"kind": "add_node", "title": "Ledger", "description": f"{CITED}\n\n- {CITED}"}]) == []
    assert faults([{"kind": "add_node", "title": "T", "description": f"{CITED} A helper rounds it."}])
    unnamed = faults([{"kind": "amend", "feature_id": "f1", "blocks": [{"text": f"- {CITED} The CLI calls this helper."}]}])
    assert [f.split("” ", 1)[1] for f in unnamed] == ["refers to “this helper” without naming it"]


def test_an_answer_with_faults_is_asked_for_once_more_and_the_better_one_kept():
    calls: list[str] = []

    def ask(*_a, fix: str = "", **_k):
        calls.append(fix)
        return [{"kind": "add_node", "title": "T", "description": CITED if fix else "Splits each expense."}]

    ops, again = checked(ask, "x")
    assert again and len(calls) == 2 and "cites no code" in calls[1]
    assert ops[0]["description"] == CITED

    worse = lambda *_a, fix="", **_k: [{"kind": "add_node", "title": "T",                    # noqa: E731
                                        "description": "It simply splits. It essentially does." if fix else "Splits."}]
    ops, again = checked(worse, "x")
    assert again and ops[0]["description"] == "Splits."               # the second answer was worse: keep the first
    assert checked(lambda *_a, **_k: [{"kind": "add_node", "title": "T", "description": CITED}], "x")[1] == 0


def test_a_reason_must_come_from_the_evidence_the_pass_was_shown():
    code = 'def save(led, path):\n    # Amounts go out as strings so the JSON never holds a float.\n    json.dump(...)\n'
    guessed = [{"kind": "add_node", "title": "Store", "description":
                "[Writes the ledger as JSON](codoc:t/ledger.py::save), with amounts as strings so that decimal precision is kept."}]
    sourced = [{"kind": "add_node", "title": "Store", "description":
                "[Writes the ledger as JSON](codoc:t/ledger.py::save), with amounts as strings so that the JSON never holds a float."}]
    found = faults(guessed, code)
    assert len(found) == 1 and "gives a reason nothing you were shown states" in found[0] and "decimal precision" in found[0]
    assert faults(sourced, code) == []
    assert faults(guessed) == []                                       # no evidence given: reasons are not checked


def test_only_comments_and_docstrings_count_as_evidence_for_a_reason():
    src = 'def to_base(amount, currency):\n    """Every rate is against USD."""\n    exact = amount * RATES[currency]  # no float\n    return exact\n'
    assert comments(src) == '"""Every rate is against USD."""\n# no float'
    said = [{"kind": "add_node", "title": "T", "description": "[Converts](codoc:m.py::to_base), so every rate is against USD."}]
    code_only = [{"kind": "add_node", "title": "T", "description": "[Converts](codoc:m.py::to_base), so the amount stays exact."}]
    assert faults(said, comments(src)) == []
    assert len(faults(code_only, comments(src))) == 1                  # "exact" is in the code, but no comment says why


def test_a_reason_still_unsourced_after_the_retry_is_cut_and_its_sentence_kept():
    ev = "# Amounts go out as strings so the JSON never holds a float."
    md = ("[Writes amounts as strings](codoc:t/l.py::save) so that decimal precision is kept.\n\n"
          "- [Rounds to cents](codoc:t/s.py::r), so sums do not drift.\n"
          "- [Writes strings](codoc:t/l.py::save) so that the JSON never holds a float.\n"
          "- Because sums drift, [it rounds](codoc:t/s.py::r).")
    out = cut_reasons([{"kind": "add_node", "title": "T", "description": md}], ev)[0]["description"]
    assert out == ("[Writes amounts as strings](codoc:t/l.py::save).\n\n"
                   "- [Rounds to cents](codoc:t/s.py::r).\n"
                   "- [Writes strings](codoc:t/l.py::save) so that the JSON never holds a float.\n"     # sourced: kept
                   "- Because sums drift, [it rounds](codoc:t/s.py::r).")                              # opens the bullet: left
    ask = lambda *_a, fix="", **_k: [{"kind": "add_node", "title": "T", "description": "[Rounds](codoc:a.py::r), so sums do not drift."}]  # noqa: E731
    assert checked(ask, evidence="")[0][0]["description"] == "[Rounds](codoc:a.py::r)."
