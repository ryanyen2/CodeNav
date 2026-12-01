"""The LLM passes: one function per prompt in ``codoc/prompts``. Each fills its template, runs
it and returns plain dicts; none reads the store or writes anything (docs/workflows.md)."""
from __future__ import annotations

import json
import logging

from codoc.doclang import DocLanguage
from codoc.llm.prompt import format_prompt, load_prompt, run_agent, split_prompt, titles_outline
from codoc.llm.provider import LLMConfig, fast_llm_config

_log = logging.getLogger(__name__)


def _call(name: str, config: LLMConfig | None, *, doc_language: DocLanguage | None = None, fix: str = "",
          **values) -> dict | list:
    """Fill prompt ``name`` and run it. ``fix`` is appended: the faults of an earlier answer."""
    prefix_tpls, volatile_tpl = split_prompt(load_prompt(name, doc_language=doc_language))
    prefix_parts = [format_prompt(t, **values) for t in prefix_tpls]
    return run_agent(format_prompt(volatile_tpl, **values) + fix, config, prefix_parts=prefix_parts)


def raw_ops(raw: dict | list) -> list[dict]:
    """The reply's ops as dicts; an ``add_node``'s temporary ``id`` is remapped by the caller."""
    ops_raw = raw.get("ops", []) if isinstance(raw, dict) else raw
    return [o for o in (ops_raw or []) if isinstance(o, dict) and isinstance(o.get("kind"), str)]


def propose_brief(
    readme: str,
    headers: list[dict],
    *,
    repo_name: str = "codebase",
    config: LLMConfig | None = None,
    doc_language: DocLanguage | None = None,
) -> dict:
    """The project's own prose read once, before any file, so each file is described as part of a
    whole: purpose, audience, out_of_scope, vocabulary, decisions, ordering (any may be empty)."""
    raw = _call(
        "bootstrap_brief", config or fast_llm_config(), doc_language=doc_language,
        repo_name=repo_name,
        readme=readme.strip() or "(this project has no README)",
        headers=json.dumps(headers, indent=2, ensure_ascii=False),
    )
    return raw if isinstance(raw, dict) else {}


def format_brief(brief: dict | None) -> str:
    """The brief as prose for a prompt (read, not parsed), or a line saying there is none."""
    none = "(no brief: describe this file on its own terms)"
    if not brief:
        return none
    out: list[str] = []
    if brief.get("purpose"):
        out.append(f"For: {brief['purpose']}")
    if brief.get("audience"):
        out.append(f"Output read by: {brief['audience']}")
    if brief.get("out_of_scope"):
        out.append("Not in scope: " + "; ".join(str(x) for x in brief["out_of_scope"]))
    terms = [f"- {v['term']}: {v.get('means', '')}" for v in brief.get("vocabulary") or [] if v.get("term")]
    if terms:
        out.append("Terms with a meaning of their own here:\n" + "\n".join(terms))

    def sentence(s) -> str:
        return str(s).strip().rstrip(".") + "."

    # Plain clauses, not labels: a file pass copies a label into a description with the fact.
    def clause(s) -> str:
        s = sentence(s)
        return s[:1].lower() + s[1:] if s[1:2].islower() else s

    choices = []
    for d in brief.get("decisions") or []:
        if d.get("choice"):
            line = f"- {sentence(d['choice'])}"
            if d.get("because"):
                line = f"- {sentence(d['choice'])[:-1]}, because {sentence(d['because'])}"
            if d.get("gave_up"):
                line += f" In exchange, {clause(d['gave_up'])}"
            choices.append(line)
    if choices:
        out.append("Choices where another was possible:\n" + "\n".join(choices))
    order = []
    for o in brief.get("ordering") or []:
        if o.get("before"):
            line = f"- {sentence(str(o['before']) + ' runs before ' + str(o.get('then', '')))}"
            if o.get("otherwise"):
                line += f" If not, {clause(o['otherwise'])}"
            order.append(line)
    if order:
        out.append("Order that matters:\n" + "\n".join(order))
    return "\n\n".join(out) or none


def propose_file_features_raw(file, chunks, edges, existing_titles, *, repo_name="codebase", config=None,
                              why=None, brief=None, doc_language=None, fix="") -> list[dict]:
    return raw_ops(_call(
        "bootstrap_file", config or fast_llm_config(), doc_language=doc_language, fix=fix,
        repo_name=repo_name, file=file,
        chunks=json.dumps(chunks, indent=2, sort_keys=True, ensure_ascii=False),
        edges=json.dumps(edges, indent=2, sort_keys=True, ensure_ascii=False),
        existing_titles="\n".join(f"- {t}" for t in existing_titles) or "(none yet)",
        brief=format_brief(brief),
        why=(json.dumps(why, indent=2, sort_keys=True, ensure_ascii=False) if why
             else "(no commit history recorded for this file)"),
    ))


def propose_organization_raw(features, edges, *, repo_name="codebase", config=None, flows=None,
                             brief=None, doc_language=None, fix="") -> list[dict]:
    return raw_ops(_call(
        "bootstrap_org", config, doc_language=doc_language, fix=fix,
        repo_name=repo_name,
        features=json.dumps(features, indent=2, ensure_ascii=False),
        edges=json.dumps(edges, indent=2, ensure_ascii=False),
        flows="\n".join(f"- {f}" for f in flows) if flows else "(no call paths could be derived)",
        brief=format_brief(brief),
    ))


def propose_tree_update_raw(
    changes: dict,
    subtree: list[dict],
    all_titles: list[dict],
    *,
    repo_name: str = "codebase",
    config: LLMConfig | None = None,
    doc_language: DocLanguage | None = None,
    fix: str = "",
) -> list[dict]:
    """The reply's ops as dicts. A reply that cannot be parsed yields no ops, not a failed pass."""
    try:
        raw = _call(
            "tree_update", config or fast_llm_config(), doc_language=doc_language, fix=fix,
            repo_name=repo_name,
            changes=json.dumps(changes, indent=2, sort_keys=True, ensure_ascii=False),
            subtree=json.dumps(subtree, indent=2, sort_keys=True, ensure_ascii=False),
            all_titles=titles_outline(all_titles),
        )
    except Exception as exc:  # noqa: BLE001 (a bad reply must not sink the pass)
        _log.warning("codoc: unparseable tree-update response (%s); no ops", exc)
        return []
    return raw_ops(raw)


def propose_translations(
    features: list[dict],
    language: DocLanguage,
    *,
    repo_name: str = "codebase",
    config: LLMConfig | None = None,
) -> dict[str, tuple[str, dict[str, str]]]:
    """``{feature_id: (title, {block_id: text})}`` for each item the model returned usably; the rest
    are omitted. Batched so siblings share terminology. Not the fast tier: it rewrites a person's prose."""
    if not features:
        return {}
    raw = _call(
        "translate", config,
        repo_name=repo_name,
        language=language.name,
        title_rule=f"A title is {language.title_rule}.",
        prose_rule=language.prose_rule,
        features=json.dumps(features, indent=2, ensure_ascii=False),
    )
    rows = raw.get("features", []) if isinstance(raw, dict) else raw
    out: dict[str, tuple[str, dict[str, str]]] = {}
    for row in rows if isinstance(rows, list) else []:
        fid = str(row.get("id") or "").strip() if isinstance(row, dict) else ""
        title, blocks = (row.get("title"), row.get("blocks") or []) if fid else (None, None)
        if not fid or not isinstance(title, str) or not isinstance(blocks, list):
            _log.warning("codoc translate: dropping malformed row %r", row)
            continue
        out[fid] = (title.strip(), {str(b["id"]): b["text"] for b in blocks
                                    if isinstance(b, dict) and isinstance(b.get("text"), str) and b.get("id")})
    return out
