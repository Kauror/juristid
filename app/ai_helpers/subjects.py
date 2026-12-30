"""The words a sent opinion can be looked for by, beside its own (docs/adr/0255, 27.12.2026).

Koda's opinions on «alampalk» are called «töötasu alammäär», and a search finds only the words
it is given. For each opinion the model names up to eight subjects as people ask for them, each
with the passage of the opinion that is about it. A subject whose passage is not in the text
word for word is dropped (ADR 0227 §7's check).

A search looks for the beginnings of words, so «miinimumpalga» does not find «miinimumpalk»: a
subject also has its other `forms` (28.12.2026), which are looked in like the subject itself.

They only help «Küsi» and ChatGPT find an opinion (`app.mcp_server.subjects`). They are shown
nowhere and are no source: what an opinion says is read from the opinion.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from app.ai_helpers import koda_said
from app.register_watch import ai_call
from app.submissions.models import OpinionSubjects, Submission

MOST = 8
SHORTEST, LONGEST = 3, 60
#: A subject is a name, not a sentence, and its passage says more than the name itself.
MOST_WORDS = 5
PASSAGE_WORDS = 3
PASSAGE_CHARS = 300
#: The genitive, and of a plural its singular too.
MOST_FORMS = 2


def _same_word(one: str, other: str) -> bool:
    """Whether they may be one word in two cases: «luba» and «loa», «ettevõte» and «ettevõtte».

    They begin alike for half of the shorter one, which a stem's change leaves in all but the
    shortest words; those need the first letter only.
    """
    shorter = min(len(one), len(other))
    alike = 1 if shorter <= 4 else (shorter + 1) // 2
    return one[:alike].casefold() == other[:alike].casefold()


def forms_of(subject: str, said: Any) -> list[str]:
    """Those of the forms given for a subject that can be the same words in another case.

    No passage bears a form out, so it may bring in no word of its own.
    """
    kept: dict[str, str] = {}
    for one in said if isinstance(said, list) else []:
        form = ai_call.clean_line(one).strip(" .,;:«»\"'") if isinstance(one, str) else ""
        words = form.split()
        if (
            len(kept) < MOST_FORMS
            and form.casefold() != subject.casefold()
            and len(form) <= LONGEST
            and form.isprintable()
            and len(words) == len(subject.split())
            and all(map(_same_word, words, subject.split()))
        ):
            kept.setdefault(form.casefold(), form)
    return list(kept.values())


def words_of(rows: Iterable[dict[str, Any]]) -> str:
    """What is looked in: each subject and each of its forms on a line of its own."""
    return "\n".join(word for row in rows for word in (row["subject"], *row.get("forms", ())))


def checked(said: Any, text: str) -> list[dict[str, Any]]:
    """Those of the model's ``{"subject", "forms", "passage"}`` rows that rest on the text."""
    kept: dict[str, dict[str, Any]] = {}
    for row in said if isinstance(said, list) else []:
        if not isinstance(row, dict) or len(kept) == MOST:
            continue
        subject = ai_call.clean_line(row.get("subject")).strip(" .,;:«»\"'")
        passage = " ".join(str(row.get("passage") or "").split())
        if (
            not SHORTEST <= len(subject) <= LONGEST
            or len(subject.split()) > MOST_WORDS
            or not subject.isprintable()
            or koda_said.scrub(subject) != subject
            or len(passage.split()) < PASSAGE_WORDS
            or len(passage) > PASSAGE_CHARS
            or not koda_said._quote_found(passage, text)
        ):
            continue
        forms = forms_of(subject, row.get("forms"))
        found = {"subject": subject, "passage": passage} | ({"forms": forms} if forms else {})
        kept.setdefault(subject.casefold(), found)
    return list(kept.values())


def store(submission: Submission, rows: list[dict[str, Any]], *, model: str) -> bool:
    """Keep the opinion's subjects; False when there are none, or it has some of this letter.

    Those read from a letter the opinion no longer stands on are replaced.
    """
    if not rows:
        return False
    said = {
        "version_id": submission.final_version_id,
        "words": words_of(rows),
        "passages": rows,
        "ai_model": model,
    }
    held, new = OpinionSubjects.objects.get_or_create(submission=submission, defaults=said)
    if new or held.version_id == submission.final_version_id:
        return new
    for name, value in said.items():
        setattr(held, name, value)
    held.save(update_fields=[*said, "updated_at"])
    return True


def readable(pks: Iterable[Any]) -> Any:
    """Those sent opinions whose text may be read by a helper: nothing «Piiratud»."""
    from app.core.enums import Visibility
    from app.register_watch import outbound
    from app.submissions.enums import NOT_AN_OPINION_KINDS, SubmissionStatus

    return (
        Submission.objects.filter(
            pk__in=list(pks),
            status=SubmissionStatus.SENT,
            matter__in=outbound.sendable_matters(),
            final_version__isnull=False,
        )
        .exclude(kind__in=NOT_AN_OPINION_KINDS)
        .exclude(visibility_override=Visibility.RESTRICTED)
        .exclude(final_version__document__visibility_override=Visibility.RESTRICTED)
        .select_related("matter", "final_version")
    )
