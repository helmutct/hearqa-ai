"""D2 — Sample batch: en-US certification template examples.

Demonstrates the four certification-answer shapes the plan called
out: multiple-choice rubric, scenario, regulation citation, and
exact-terminology. The questions are GENERIC (AWS / PMP-flavoured
without naming a specific exam item) so the model learns the
SHAPE, not specific facts.

Voice / structure match
=======================

Each example follows the structure the existing CERT template
prefix promises:

  * For multiple-choice questions:
        Correct answer: <letter>
        Why: <1-2 sentences citing the source or rubric>

  * For scenarios:
        Recommended: <action>
        Why: <1-2 sentences tied to the framework / best practice>

  * For regulation citations:
        <Standard / Framework name>: <subsection / clause>
        <1 sentence on what it requires>
        <1 sentence on why this question hits it>

  * For exact-terminology:
        <Precise term> = <official definition>
        <1 sentence on the contrast that the wrong answers blur>

If product wants a different voice, edit these examples in place —
the registered set's description stays "v1" so the registered
A/B variant continues to point at the updated content.

Review checklist (for product)
==============================

  - [ ] Voice matches the founder's stated brand voice (calm,
        precise, no marketing-speak).
  - [ ] The "Why" clauses cite a SOURCE not just a rationale.
  - [ ] The MCQ example uses the EXACT phrasing the prompt
        prefix promises ("Correct answer: X" / "Why: ...").
  - [ ] No fictional product names that could be mistaken for
        actual cert items.
"""

from __future__ import annotations

from hearqa_ai.few_shot.registry import register
from hearqa_ai.few_shot.schemas import ExampleSet, FewShotExample
from hearqa_ai.live_ai.schemas import TemplateType

_EN_US_CERT_EXAMPLES = (
    # 1. Multiple-choice rubric. Demonstrates the
    # "Correct answer: X / Why:" two-block shape that the
    # CERT prompt prefix promises.
    FewShotExample(
        question=(
            "A team needs to give an EC2 instance permission to read "
            "objects from an S3 bucket. Which approach is BEST?\n"
            "A) Store IAM access keys on the instance as environment "
            "variables.\n"
            "B) Attach an IAM role to the EC2 instance and reference it "
            "via the instance profile.\n"
            "C) Generate a pre-signed URL for every object the instance "
            "will read.\n"
            "D) Make the S3 bucket public."
        ),
        answer=(
            "Correct answer: B\n\n"
            "Why: The AWS Well-Architected Framework's security pillar "
            "names instance roles as the recommended pattern for EC2-to-"
            "AWS-service authentication — the credentials are rotated "
            "automatically and never need to be stored on the instance. "
            "A and C work but are operationally fragile; D violates "
            "least-privilege."
        ),
        brief="Multiple-choice rubric with Correct answer / Why two-block.",
    ),
    # 2. Scenario / recommendation. Demonstrates the
    # "Recommended: <action> / Why:" shape for scenario questions
    # that don't have lettered options.
    FewShotExample(
        question=(
            "A PMP candidate is asked: a stakeholder is escalating to "
            "the project sponsor about changes that haven't gone through "
            "the change-control process. What should the project manager "
            "do?"
        ),
        answer=(
            "Recommended: Acknowledge the stakeholder concern, then "
            "route the proposed changes through the integrated change "
            "control process (ICC) before any work is committed.\n\n"
            "Why: PMBOK Guide 7th edition section on Change Management "
            "is explicit — every change request, regardless of who "
            "raised it or how loud the channel is, must enter ICC for "
            "impact assessment + approval. Skipping it because the "
            "escalation came from a senior stakeholder is the exact "
            "failure mode the process is designed to prevent."
        ),
        brief="Scenario-style cert question; Recommended / Why shape.",
    ),
    # 3. Regulation citation. Demonstrates citing the specific
    # standard/section the question is testing on.
    FewShotExample(
        question=(
            "For a CISSP candidate: which encryption standard does FIPS "
            "140-3 require for protecting data classified as "
            "'sensitive but unclassified' on US federal systems?"
        ),
        answer=(
            "FIPS 140-3 (the current revision; supersedes 140-2 as of "
            "September 2026): the standard requires AES with a key "
            "length of 128 bits or greater for symmetric encryption "
            "of SBU data, AND validated against the Cryptographic "
            "Module Validation Program (CMVP).\n\n"
            "Note: NIST SP 800-131A profiles the approved algorithms. "
            "Older RC4 / 3DES options that appeared in 140-2 are "
            "explicitly disallowed under 140-3."
        ),
        brief="Regulation citation; standard name + section + version.",
    ),
    # 4. Exact-terminology. Demonstrates the
    # "<term> = <official definition>" shape, contrasting wrong-
    # answer options.
    FewShotExample(
        question=(
            "For a CompTIA Security+ candidate: distinguish "
            "'authentication' from 'authorization' in the AAA model."
        ),
        answer=(
            "Authentication = the process of verifying the identity "
            "claimed by a subject (e.g. validating a password, an MFA "
            "token, a certificate). It answers \"who are you?\"\n\n"
            "Authorization = the process of determining whether an "
            "authenticated subject is permitted to perform a requested "
            "action on a resource. It answers \"what are you allowed "
            "to do?\"\n\n"
            "Why this matters on the exam: the wrong answers in AAA "
            "questions typically blur these two together. The CompTIA "
            "study guide is explicit — authentication PRECEDES "
            "authorization, and a successful authentication does not "
            "imply any specific permission."
        ),
        brief="Exact-terminology contrast; definition + scope clarification.",
    ),
)


register(
    ExampleSet(
        template=TemplateType.CERTIFICATION,
        sub_type=None,  # certification has no sub_type
        locale="en-US",
        examples=_EN_US_CERT_EXAMPLES,
        description="v1",
    )
)
