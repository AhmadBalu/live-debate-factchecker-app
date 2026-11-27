"""Regression tests for the claim pipeline.

Run:  python tests/test_pipeline.py           # extraction only, no network
      python tests/test_pipeline.py --verify  # also verifies three claims (network)

Every case here exists because it broke in a live debate.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pipeline as P  # noqa: E402


# (utterance, expected number of claims)
EXTRACTION = [
    # greeting / self-description are not claims
    ("Hello everyone, thanks for having me.", 0),
    ("I am from Palestine and my name is Ahmad.", 0),
    # falsity is never grounds for exclusion, and never grounds for correction
    ("Israel was formed in 1999.", 1),
    ("The pyramids of Giza were once inhabited by Jesus.", 1),
    # an instruction to the audience asserts nothing
    ("listen to Professor Robert Pape of the University of Chicago", 0),
    # a verdict on a faith is not a fact
    ("Islam is a religion of violence.", 0),
    ("Islam isn't a religion of peace.", 0),
    # a ranking is not a fact
    ("Winston Churchill was the greatest statesman of the 20th century.", 0),
    # moral judgement, not a checkable assertion
    ("Churchill was wrong to bomb Dresden.", 0),
    # a bare figure pointing at an unnamed "him"
    ("12 million people supported him.", 0),
    # the normal case
    ("Unemployment in Saudi Arabia fell to 3.5 percent in 2024.", 1),
]


def check_extraction() -> int:
    bad = 0
    for text, want in EXTRACTION:
        claims, reason = P.extract(text)
        ok = len(claims) == want
        bad += 0 if ok else 1
        print("%s want=%d got=%d [%s] %s" % (
            "ok  " if ok else "FAIL", want, len(claims), reason, text[:60]))
    return bad


COMPRESS = ("if the trajectory continues as it is if the trajectory continues as it is "
            "then you have to kill 3 million Palestinian civilians in order to kill 30 000 "
            "hamas fighters if you want to extinguish them at this rate them annihilate them "
            "destroy them you have to")


def check_compression() -> int:
    claims, _ = P.extract(COMPRESS, "The speaker was discussing casualty ratios in Gaza.")
    bad = 0
    if len(claims) != 1:
        print("FAIL compression: expected 1 claim, got", len(claims)); bad += 1
    else:
        c = claims[0]["claim"]
        if len(c) > 220 or "3 million" not in c or "30,000" not in c:
            print("FAIL compression:", c[:120]); bad += 1
        else:
            print("ok   compression ->", c)
    return bad


def check_guards() -> int:
    bad = 0
    if not P._EVALUATIVE.search("Islam is a religion of peace"):
        print("FAIL evaluative guard"); bad += 1
    if not P._DIRECTIVE.match("listen to the professor"):
        print("FAIL directive guard"); bad += 1
    if not P._introduces_numbers("The war ended in 1945.", "the war ended"):
        print("FAIL numeric guard"); bad += 1
    if P._introduces_numbers("The war ended in 1945.", "the war ended in 1945"):
        print("FAIL numeric guard false positive"); bad += 1
    if bad == 0:
        print("ok   structural guards")
    return bad


VERIFY = [
    ("Israel was formed in 1999.", "REFUTED"),
    ("Alarismi came up with not just algebra but algorithms.", "SUPPORTED"),
    ("The Eiffel Tower is 330 metres tall.", "SUPPORTED"),
]


def check_verify() -> int:
    bad = 0
    for claim, want in VERIFY:
        v = P.verify_claim(claim)
        ok = v["verdict"] == want
        bad += 0 if ok else 1
        print("%s want=%-10s got=%-11s %s" % (
            "ok  " if ok else "FAIL", want, v["verdict"], claim[:52]))
    return bad


if __name__ == "__main__":
    failures = check_extraction() + check_compression() + check_guards()
    if "--verify" in sys.argv:
        failures += check_verify()
    print("\n%s" % ("ALL PASS" if failures == 0 else "%d FAILURES" % failures))
    sys.exit(1 if failures else 0)
