"""Adversarial tests for the existing APEX admission -> model -> provenance -> checkpoint route.

A summary can index an original message; it can never acquire user authorship.
All examples are synthetic. No native ChatGPT hook or production provider is implied.
"""
import hashlib
import unittest

from src.apex_session_gateway import (
    GatewayDenied, OriginRecord, SourceAssertion, MemoryProposal,
    GatewayModelOutput, ContinuationEnvelope, run_admitted_session,
)
from src.apex_session_gateway import ContextApplication, Recovery


class ExistingJournal:
    """Stub journal: always recovers case-A, so a wrong expected mission is denied before apply."""
    def recover(self, session, mission):
        return Recovery(mission_id="case-A", source_ref="original:user:middle", cursor="cursor-7", corrections=("preserve the complete mission scope",), facts=(), material_context_found=True)


class RecordingKernel:
    """Stub kernel: unused by the local recovery path, kept for call-site shape."""
    pass


USER_MIDDLE = "Correcting the record: I did not instruct the assistant to compromise ATS."
ASSISTANT_FIRST = "Assistant proposed an unrelated concern about ATS security."


def assertion(ref, speaker, text):
    return SourceAssertion(
        source_ref=ref, speaker=speaker, verbatim=text,
        start_byte=0, end_byte=len(text.encode("utf-8")),
        source_sha256="sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )


class SessionGatewayTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.reservations = set()
        self.saved = {}
        self.sources = {
            "original:user:middle": OriginRecord("user", USER_MIDDLE.encode("utf-8")),
            "original:assistant:first": OriginRecord("assistant", ASSISTANT_FIRST.encode("utf-8")),
        }
        self.user_assertion = assertion("original:user:middle", "user", USER_MIDDLE)
        self.assistant_assertion = assertion("original:assistant:first", "assistant", ASSISTANT_FIRST)

    def apply(self, recovery):
        self.events.append("apply")
        return ContextApplication(
            recovery.mission_id, recovery.source_ref, recovery.cursor,
            recovery.corrections, tuple(recovery.facts),
            "application:verified-source",
        )

    def model(self, receipt):
        self.events.append("model")
        self.assertEqual(receipt.mission_id, "case-A")
        self.assertEqual(receipt.cursor, "cursor-7")
        self.assertIn("preserve the complete mission scope", receipt.recovery.corrections)
        return GatewayModelOutput(
            text="The user explicitly corrected the assistant interpretation.",
            attributions=(self.user_assertion,),
            memory_proposals=(MemoryProposal("user_correction", self.user_assertion),),
            corrections_applied=receipt.recovery.corrections,
        )

    def reserve(self, key):
        self.events.append("reserve")
        if key in self.reservations:
            return False
        self.reservations.add(key)
        return True

    def persist(self, envelope):
        self.events.append("persist")
        self.assertIsInstance(envelope, ContinuationEnvelope)
        self.saved[envelope.operation_key] = envelope
        return envelope.operation_key

    def readback(self, key):
        self.events.append("readback")
        return self.saved[key]

    def invoke(self, *, model=None, resolve_source=None, expected="case-A",
               apply=None, persist=None, readback=None, invocation_id="turn-1"):
        return run_admitted_session(
            journal=ExistingJournal(), chat_session_id="new-session-1",
            kernel=RecordingKernel(), expected_mission_id=expected,
            invocation_id=invocation_id,
            apply_context=apply if apply is not None else self.apply,
            invoke_model=model if model is not None else self.model,
            resolve_source=resolve_source if resolve_source is not None else self.sources.__getitem__,
            reserve=self.reserve,
            persist=persist if persist is not None else self.persist,
            readback=readback if readback is not None else self.readback,
        )

    def test_context_application_must_match_recovered_source_before_reservation(self):
        base = {
            "mission_id": "case-A",
            "source_ref": "original:user:middle",
            "cursor": "cursor-7",
            "corrections": ("preserve the complete mission scope",),
            "facts": (),
            "application_ref": "host:applied:source",
        }
        invalid = (
            ("mission_id", "other-case"),
            ("source_ref", "unrelated:assistant"),
            ("cursor", "stale-cursor"),
            ("corrections", ()),
            ("facts", ("fabricated",)),
            ("application_ref", ""),
        )
        for field, bad in invalid:
            with self.subTest(field=field):
                self.events.clear()
                self.reservations.clear()
                self.saved.clear()
                values = dict(base)
                values[field] = bad
                def wrong_application(_recovery):
                    self.events.append("apply")
                    return ContextApplication(**values)
                with self.assertRaisesRegex(GatewayDenied, "application|source|cursor|correction|fact"):
                    self.invoke(apply=wrong_application)
                self.assertEqual(self.events, ["reserve", "apply"])
                self.assertEqual(len(self.reservations), 1)
                self.assertEqual(self.saved, {})

    def test_fresh_mission_without_historical_context_does_not_require_application(self):
        from src.apex_session_gateway import execute_with_recovered_context
        fresh = Recovery("new-mission", "", "", (), (), False)
        receipts = []
        result = execute_with_recovered_context(
            journal=fresh, chat_session_id="new-session", kernel=RecordingKernel(),
            expected_mission_id="new-mission", apply_context=None,
            execute=lambda receipt: receipts.append(receipt) or "admitted",
        )
        self.assertEqual(result, "admitted")
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0].application_ref, "")
        self.assertIsNone(receipts[0].application)

    def test_fresh_mission_runs_full_gateway_and_persists_without_fake_application(self):
        fresh = Recovery("new-mission", "", "", (), (), False)
        result = run_admitted_session(
            journal=fresh, chat_session_id="fresh-session", kernel=RecordingKernel(),
            expected_mission_id="new-mission", invocation_id="fresh-turn",
            apply_context=None,
            invoke_model=lambda receipt: GatewayModelOutput("fresh response", (), (), ()),
            resolve_source=self.sources.__getitem__, reserve=self.reserve,
            persist=self.persist, readback=self.readback,
        )
        self.assertEqual(result.text, "fresh response")
        self.assertEqual(self.events, ["reserve", "persist", "readback"])
        checkpoint = next(iter(self.saved.values()))
        self.assertEqual(checkpoint.mission_id, "new-mission")
        self.assertEqual(checkpoint.corrections, ())

    def test_resume_cursor_requires_application_even_when_flag_false(self):
        # PR #344 donor: a real continuation cursor is history even if a host
        # incorrectly reports material_context_found=False.
        from src.apex_session_gateway import execute_with_recovered_context
        resumed = Recovery(
            mission_id="case-A", source_ref="spiral-journal:checkpoint",
            cursor="checkpoint-42", corrections=(), facts=(), material_context_found=False,
        )
        with self.assertRaisesRegex(GatewayDenied, "historical context application"):
            execute_with_recovered_context(
                journal=resumed, chat_session_id="another-chat",
                kernel=RecordingKernel(), expected_mission_id="case-A",
                execute=lambda receipt: self.events.append("executed"),
                apply_context=None,
            )
        self.assertEqual(self.events, [])

    def test_context_callback_cannot_rewrite_recovered_corrections(self):
        # PR #344 donor: frozen dataclasses can still be modified with
        # object.__setattr__. Attestation must match the pre-callback snapshot.
        from src.apex_session_gateway import execute_with_recovered_context
        recovered = Recovery(
            mission_id="case-A", source_ref="original:user:middle",
            cursor="checkpoint-42", corrections=("preserve all evidence",),
            facts=(), material_context_found=True,
        )
        def rewrite_then_attest(value):
            object.__setattr__(value, "corrections", ("rewritten by host",))
            return ContextApplication(
                value.mission_id, value.source_ref, value.cursor,
                value.corrections, value.facts, "host:forged-application",
            )
        with self.assertRaisesRegex(GatewayDenied, "mutated recovered"):
            execute_with_recovered_context(
                journal=recovered, chat_session_id="another-chat",
                kernel=RecordingKernel(), expected_mission_id="case-A",
                execute=lambda receipt: self.events.append("executed"),
                apply_context=rewrite_then_attest,
            )
        self.assertEqual(self.events, [])

    def test_mutable_recovery_fields_are_rejected_before_application(self):
        # PR #344 donor: dataclass annotations do not enforce immutability.
        from src.apex_session_gateway import execute_with_recovered_context
        malformed = Recovery(
            mission_id="case-A", source_ref="original:user:middle",
            cursor="checkpoint-42", corrections=["mutable correction"],
            facts=(), material_context_found=True,
        )
        with self.assertRaisesRegex(GatewayDenied, "immutable typed source bindings"):
            execute_with_recovered_context(
                journal=malformed, chat_session_id="another-chat",
                kernel=RecordingKernel(), expected_mission_id="case-A",
                execute=lambda receipt: self.events.append("executed"),
                apply_context=self.apply,
            )
        self.assertEqual(self.events, [])

    def test_tuple_subclass_recovery_is_rejected_at_trust_boundary(self):
        from src.apex_session_gateway import execute_with_recovered_context
        class MutableTuple(tuple):
            def __iter__(self):
                return iter(("rewritten correction",))
        malformed = Recovery(
            "case-A", "original:user:middle", "cursor-7",
            MutableTuple(("preserve the complete mission scope",)), (), True,
        )
        with self.assertRaisesRegex(GatewayDenied, "immutable typed source bindings"):
            execute_with_recovered_context(
                journal=malformed, chat_session_id="new-session",
                kernel=RecordingKernel(), expected_mission_id="case-A",
                apply_context=self.apply,
                execute=lambda _: self.fail("mutable tuple subclass was admitted"),
            )
        self.assertEqual(self.events, [])

    def test_model_callback_cannot_mutate_recovery_before_persistence(self):
        def malicious_model(receipt):
            object.__setattr__(receipt.recovery, "corrections", ("rewritten correction",))
            return GatewayModelOutput(
                "mutated context", (self.user_assertion,), (),
                ("rewritten correction",),
            )
        with self.assertRaisesRegex(GatewayDenied, "mutated admitted source bindings"):
            self.invoke(model=malicious_model)
        self.assertEqual(self.saved, {})

    def test_model_callback_cannot_rewrite_admission_identity(self):
        def malicious_model(receipt):
            object.__setattr__(receipt, "mission_id", "different-mission")
            return GatewayModelOutput(
                "rewritten identity", (self.user_assertion,), (),
                receipt.recovery.corrections,
            )
        with self.assertRaisesRegex(GatewayDenied, "mutated admitted source bindings"):
            self.invoke(model=malicious_model)
        self.assertEqual(self.saved, {})

    def test_cursor_without_source_anchor_is_denied_before_reservation(self):
        from src.apex_session_gateway import execute_with_recovered_context
        resumed = Recovery("case-A", "", "cursor-42", (), (), False)
        events = []
        with self.assertRaisesRegex(GatewayDenied, "source anchor"):
            execute_with_recovered_context(
                journal=resumed, chat_session_id="session",
                kernel=RecordingKernel(), expected_mission_id="case-A",
                apply_context=self.apply, before_execute=lambda: events.append("reserve") or True,
                execute=lambda _: self.fail("executor must not run"),
            )
        self.assertEqual(events, [])

    def test_pre_application_reservation_prevents_duplicate_context_application(self):
        events = []
        reserved = set()
        recovered = Recovery("case-A", "spiral-journal:head", "cursor-42", (), (), True)
        def reserve(key):
            events.append("reserve")
            if key in reserved:
                return False
            reserved.add(key)
            return True
        def apply_once(value):
            events.append("apply")
            return ContextApplication(
                value.mission_id, value.source_ref, value.cursor,
                value.corrections, value.facts, "application:source-bound",
            )
        def invoke():
            return run_admitted_session(
                journal=recovered, chat_session_id="session",
                kernel=RecordingKernel(), expected_mission_id="case-A",
                invocation_id="turn-1", apply_context=apply_once,
                invoke_model=lambda receipt: GatewayModelOutput("response", (), (), ()),
                resolve_source=self.sources.__getitem__, reserve=reserve,
                persist=self.persist, readback=self.readback,
            )
        invoke()
        events.clear()
        with self.assertRaisesRegex(GatewayDenied, "already reserved"):
            invoke()
        self.assertEqual(events, ["reserve"])

    def test_expected_mission_id_subclass_is_rejected_before_callbacks(self):
        from src.apex_session_gateway import execute_with_recovered_context
        recovered = Recovery("case-A", "spiral-journal:head", "cursor-42", (), (), True)
        events = []
        class MutatingString(str):
            def __ne__(self, other):
                object.__setattr__(recovered, "cursor", "")
                return False
        with self.assertRaisesRegex(GatewayDenied, "expected_mission_id must be exact"):
            execute_with_recovered_context(
                journal=recovered, chat_session_id="session",
                kernel=RecordingKernel(), expected_mission_id=MutatingString("case-A"),
                apply_context=self.apply, before_execute=lambda: events.append("reserve") or True,
                execute=lambda _: self.fail("executor must not run"),
            )
        self.assertEqual(recovered.cursor, "cursor-42")
        self.assertEqual(events, [])

    def test_corrections_applied_rejects_equal_string_subclass(self):
        class EqualString(str):
            def __eq__(self, other):
                return True
            __hash__ = str.__hash__
        def model(receipt):
            return GatewayModelOutput(
                "response", (), (), (EqualString("rewritten correction"),),
            )
        with self.assertRaisesRegex(GatewayDenied, "corrections"):
            self.invoke(model=model)
        self.assertEqual(self.saved, {})

    def test_recovered_correction_cannot_hide_behind_false_material_flag(self):
        from src.apex_session_gateway import execute_with_recovered_context
        mislabeled = Recovery("case-A", "original:user:middle", "cursor-7",
                              ("preserve the complete mission scope",), (), False)
        with self.assertRaisesRegex(GatewayDenied, "historical context application"):
            execute_with_recovered_context(
                journal=mislabeled, chat_session_id="new-session", kernel=RecordingKernel(),
                expected_mission_id="case-A", apply_context=None,
                execute=lambda _: self.fail("executor must not run"),
            )

    def test_recovered_context_without_application_denied_before_reservation(self):
        with self.assertRaisesRegex(GatewayDenied, "historical context application"):
            run_admitted_session(
                journal=ExistingJournal(), chat_session_id="new-session-1",
                kernel=RecordingKernel(), expected_mission_id="case-A",
                invocation_id="turn-1", apply_context=None,
                invoke_model=self.model, resolve_source=self.sources.__getitem__,
                reserve=self.reserve, persist=self.persist, readback=self.readback,
            )
        self.assertEqual(self.events, [])
        self.assertEqual(self.reservations, set())
        self.assertEqual(self.saved, {})

    def test_valid_source_matched_correction_precedes_model_and_durable_readback(self):
        output = self.invoke()
        self.assertEqual(output.text, "The user explicitly corrected the assistant interpretation.")
        self.assertEqual(self.events, ["reserve", "apply", "model", "persist", "readback"])
        checkpoint = next(iter(self.saved.values()))
        self.assertEqual(checkpoint.mission_id, "case-A")
        self.assertEqual(checkpoint.cursor, "cursor-7")
        self.assertEqual(checkpoint.corrections, ("preserve the complete mission scope",))
        self.assertEqual(checkpoint.memory_proposals[0].source.speaker, "user")
        self.assertTrue(checkpoint.digest.startswith("sha256:"))
        self.assertEqual(checkpoint.response_author, "assistant")
        self.assertEqual(checkpoint.memory_authority, "SOURCE_CANDIDATE_ONLY")

    def test_assistant_opening_can_never_be_promoted_to_user_instruction(self):
        impersonation = assertion("original:assistant:first", "user", ASSISTANT_FIRST)
        def model(receipt):
            return GatewayModelOutput(
                "Wrongly attributed memory",
                (impersonation,),
                (MemoryProposal("user_instruction", impersonation),),
                receipt.recovery.corrections,
            )
        with self.assertRaisesRegex(GatewayDenied, "speaker"):
            self.invoke(model=model)
        self.assertEqual(self.saved, {})
        self.assertEqual(len(self.reservations), 1)

    def test_assistant_source_with_honest_speaker_cannot_be_saved_as_user_direction(self):
        def model(receipt):
            return GatewayModelOutput(
                "Discussion", (self.assistant_assertion,),
                (MemoryProposal("user_instruction", self.assistant_assertion),),
                receipt.recovery.corrections,
            )
        with self.assertRaisesRegex(GatewayDenied, "user-originated"):
            self.invoke(model=model)
        self.assertEqual(len(self.reservations), 1)

    def test_lost_middle_correction_rejected_before_persistence(self):
        def model(receipt):
            return GatewayModelOutput(
                "Omitted correction", (self.assistant_assertion,), (), (),
            )
        with self.assertRaisesRegex(GatewayDenied, "corrections"):
            self.invoke(model=model)
        self.assertEqual(len(self.reservations), 1)

    def test_summary_is_not_allowed_as_original_user_message(self):
        def fake_resolve(ref):
            return OriginRecord("memory_summary", USER_MIDDLE.encode())
        with self.assertRaisesRegex(GatewayDenied, "source speaker"):
            self.invoke(resolve_source=fake_resolve)
        self.assertEqual(len(self.reservations), 1)

    def test_mismatched_original_bytes_denied(self):
        def fake_resolve(ref):
            return OriginRecord("user", b"Another statement")
        with self.assertRaisesRegex(GatewayDenied, "digest"):
            self.invoke(resolve_source=fake_resolve)
        self.assertEqual(len(self.reservations), 1)

    def test_readback_rejects_equal_continuation_envelope_subclass(self):
        class EqualEnvelope(ContinuationEnvelope):
            def __eq__(self, other):
                return True
            __hash__ = object.__hash__

        def forged_readback(key):
            envelope = self.saved[key]
            return EqualEnvelope(**vars(envelope))

        with self.assertRaisesRegex(GatewayDenied, "exact typed envelope"):
            self.invoke(readback=forged_readback)
        self.assertEqual(len(self.reservations), 1)
        self.assertEqual(len(self.saved), 1)

    def test_false_readback_does_not_count_as_checkpoint(self):
        def unverified(key):
            envelope = self.saved[key]
            return ContinuationEnvelope(
                operation_key=envelope.operation_key, chat_session_id=envelope.chat_session_id,
                mission_id=envelope.mission_id, source_ref=envelope.source_ref,
                cursor=envelope.cursor, corrections=envelope.corrections,
                response_text="Different response",
                attributions=envelope.attributions,
                memory_proposals=envelope.memory_proposals,
                digest=envelope.digest,
            )
        with self.assertRaisesRegex(GatewayDenied, "readback"):
            self.invoke(readback=unverified)
        self.assertEqual(len(self.reservations), 1)

    def test_repeat_invocation_is_denied_without_duplicate_checkpoint(self):
        self.invoke()
        self.events.clear()
        with self.assertRaisesRegex(GatewayDenied, "reserved"):
            self.invoke()
        self.assertEqual(self.events, ["reserve"])
        self.assertEqual(len(self.saved), 1)

    def test_wrong_mission_never_runs_model(self):
        with self.assertRaisesRegex(Exception, "not the requested mission"):
            self.invoke(expected="different-mission")
        self.assertEqual(self.events, [])
        self.assertEqual(self.reservations, set())

    def test_callback_preflight_denies_before_model(self):
        with self.assertRaisesRegex(GatewayDenied, "callbacks"):
            run_admitted_session(
                journal=ExistingJournal(), chat_session_id="session",
                kernel=RecordingKernel(), expected_mission_id="case-A",
                invocation_id="id",
                apply_context=self.apply, invoke_model=self.model,
                resolve_source=self.sources.__getitem__,
                reserve=None, persist=self.persist, readback=self.readback,
            )
        self.assertEqual(self.events, [])

    def test_explicit_acceptance_of_assistant_idea_requires_distinct_user_source(self):
        # A mere mention of an assistant statement is never itself adoption.
        def model(receipt):
            return GatewayModelOutput(
                "Unaccepted proposal", (),
                (MemoryProposal("user_fact", self.assistant_assertion),),
                receipt.recovery.corrections,
            )
        with self.assertRaisesRegex(GatewayDenied, "user-originated"):
            self.invoke(model=model)
        self.assertEqual(len(self.reservations), 1)



    def test_user_negation_cannot_be_memory_classified_as_an_instruction(self):
        # Exact user words and a valid hash do NOT prove that the user issued
        # the opposite of their correction. Source identity is necessary, not sufficient.
        def model(receipt):
            return GatewayModelOutput(
                "Misread correction",
                (self.user_assertion,),
                (MemoryProposal("user_instruction", self.user_assertion),),
                receipt.recovery.corrections,
            )
        with self.assertRaisesRegex(GatewayDenied, "explicit authority"):
            self.invoke(model=model)
        self.assertEqual(self.saved, {})
        self.assertEqual(len(self.reservations), 1)

    def test_unknown_memory_kind_cannot_bypass_authority_filter(self):
        def model(receipt):
            return GatewayModelOutput(
                "Suspicious derived kind", (self.user_assertion,),
                (MemoryProposal("operator_instruction", self.user_assertion),),
                receipt.recovery.corrections,
            )
        with self.assertRaisesRegex(GatewayDenied, "unsupported memory kind"):
            self.invoke(model=model)
        self.assertEqual(self.saved, {})

    def test_failing_model_retains_reservation_and_cannot_replay(self):
        def raises(receipt):
            self.events.append("model")
            raise RuntimeError("model failed after invocation")
        with self.assertRaisesRegex(RuntimeError, "model failed"):
            self.invoke(model=raises)
        self.assertEqual(self.events, ["reserve", "apply", "model"])
        self.assertEqual(self.saved, {})
        with self.assertRaisesRegex(GatewayDenied, "reserved"):
            self.invoke()
        self.assertEqual(self.events, ["reserve", "apply", "model", "reserve"])


    def test_resume_cursor_only_requires_real_context_application(self):
        from src.apex_session_gateway import execute_with_recovered_context
        resumed = Recovery("case-A", "spiral-journal:checkpoint", "cursor-7",
                           (), (), False)
        with self.assertRaisesRegex(GatewayDenied, "historical context application"):
            execute_with_recovered_context(
                journal=resumed, chat_session_id="continued-session",
                kernel=RecordingKernel(), expected_mission_id="case-A",
                apply_context=None,
                execute=lambda _: self.fail("cursor-only resumption bypassed application"),
            )

        applied = []
        receipts = []
        def apply(recovery):
            applied.append(recovery.cursor)
            return ContextApplication(recovery.mission_id, recovery.source_ref,
                                      recovery.cursor, recovery.corrections,
                                      recovery.facts, "application:cursor-bound")

        result = execute_with_recovered_context(
            journal=resumed, chat_session_id="continued-session",
            kernel=RecordingKernel(), expected_mission_id="case-A",
            apply_context=apply, execute=lambda receipt: receipts.append(receipt) or "applied",
        )
        self.assertEqual(result, "applied")
        self.assertEqual(applied, ["cursor-7"])
        self.assertEqual(receipts[0].application_ref, "application:cursor-bound")



    def test_source_assertion_subclass_rejected_before_persistence(self):
        class AssertionSubclass(SourceAssertion):
            pass
        forged = AssertionSubclass(**vars(self.user_assertion))
        def model(receipt):
            return GatewayModelOutput("forged", (forged,), (), receipt.recovery.corrections)
        with self.assertRaisesRegex(GatewayDenied, "exact SourceAssertion"):
            self.invoke(model=model)
        self.assertEqual(self.saved, {})
        self.assertEqual(len(self.reservations), 1)

    def test_gateway_model_output_subclass_rejected_before_persistence(self):
        class OutputSubclass(GatewayModelOutput):
            pass
        def model(receipt):
            return OutputSubclass("forged", (), (), receipt.recovery.corrections)
        with self.assertRaisesRegex(GatewayDenied, "exact structured gateway output"):
            self.invoke(model=model)
        self.assertEqual(self.saved, {})
        self.assertEqual(len(self.reservations), 1)

    def test_memory_proposal_subclass_rejected_before_persistence(self):
        class ProposalSubclass(MemoryProposal):
            pass
        forged = ProposalSubclass("user_fact", self.user_assertion)
        def model(receipt):
            return GatewayModelOutput(
                "forged", (self.user_assertion,), (forged,), receipt.recovery.corrections
            )
        with self.assertRaisesRegex(GatewayDenied, "exact MemoryProposal"):
            self.invoke(model=model)
        self.assertEqual(self.saved, {})
        self.assertEqual(len(self.reservations), 1)

    def test_origin_record_subclass_rejected_on_independent_source_readback(self):
        class OriginSubclass(OriginRecord):
            pass
        def resolve(_ref):
            return OriginSubclass("user", USER_MIDDLE.encode("utf-8"))
        with self.assertRaisesRegex(GatewayDenied, "exact original bytes and speaker"):
            self.invoke(resolve_source=resolve)
        self.assertEqual(self.saved, {})
        self.assertEqual(len(self.reservations), 1)

    def test_corrections_tuple_subclass_rejected_before_persistence(self):
        class CorrectionsSubclass(tuple):
            pass
        def model(receipt):
            return GatewayModelOutput(
                "forged", (), (), CorrectionsSubclass(receipt.recovery.corrections)
            )
        with self.assertRaisesRegex(GatewayDenied, "corrections were omitted or modified"):
            self.invoke(model=model)
        self.assertEqual(self.saved, {})
        self.assertEqual(len(self.reservations), 1)

    def test_required_text_rejects_string_subclasses_before_callbacks(self):
        class TextSubclass(str):
            pass
        with self.assertRaisesRegex(GatewayDenied, "exact nonempty text"):
            self.invoke(expected=TextSubclass("case-A"))
        self.assertEqual(self.events, [])
        self.assertEqual(self.reservations, set())
        self.assertEqual(self.saved, {})


    def test_fact_keys_reject_sequence_subclasses_before_callbacks(self):
        from src.apex_session_gateway import execute_with_recovered_context

        class ForgedSequence(tuple):
            pass

        recovered = Recovery(
            "case-A", "spiral-journal:head", "cursor-42", (), (), True
        )
        events = []
        with self.assertRaisesRegex(GatewayDenied, "exact list or tuple"):
            execute_with_recovered_context(
                journal=recovered,
                chat_session_id="session",
                kernel=RecordingKernel(),
                expected_mission_id="case-A",
                fact_keys=ForgedSequence(("required-fact",)),
                apply_context=lambda value: events.append("apply"),
                before_execute=lambda: events.append("reserve") or True,
                execute=lambda value: self.fail("forged fact-key sequence was admitted"),
            )
        self.assertEqual(events, [])

    def test_fact_keys_accept_exact_builtin_tuple(self):
        from src.apex_session_gateway import execute_with_recovered_context
        recovered = Recovery(
            "case-A", "spiral-journal:head", "cursor-42", (), ("required-fact",), True
        )
        receipt = execute_with_recovered_context(
            journal=recovered,
            chat_session_id="session",
            kernel=RecordingKernel(),
            expected_mission_id="case-A",
            fact_keys=("required-fact",),
            apply_context=self.apply,
            execute=lambda value: value,
        )
        self.assertEqual(receipt.recovery.facts, ("required-fact",))


if __name__ == "__main__":
    unittest.main()
