import asyncio

from discovery import discover, extract_channels
from reader import read_ticket


class FakeFactory:
    def __init__(self):
        self.asked = []

    async def call(self, tool, args, **kw):
        if tool == "view":
            return {"personas": [{"id": "tomas", "suggested_questions": ["Which refunds need your approval?"]},
                                 {"id": "sam"}]}
        self.asked.append((args["persona_id"], args["question"]))
        return {"persona_id": args["persona_id"], "reply": "Use #finance-approvals, not #general."}


def test_extract_channels():
    assert extract_channels("Use #Refund-Approvals; see also #ops.") == ["#refund-approvals", "#ops"]
    assert extract_channels("no channel here, issue #") == []


def test_discover_asks_every_person_and_collects_channels(tmp_path):
    fake = FakeFactory()
    facts = asyncio.run(discover(fake, "ord1", tmp_path))
    assert {p for p, _ in fake.asked} == {"tomas", "sam"}
    assert facts["channels"] == ["#finance-approvals", "#general"]
    assert (tmp_path / "ord1.jsonl").exists()


def test_reader_gift_present_and_bent_hole_are_defects():
    assert read_ticket("I received a down jacket as a present, wrong size").gift_recipient
    assert read_ticket("The tent stakes arrived bent").defective
    assert read_ticket("The socks got a hole on the first walk").defective
