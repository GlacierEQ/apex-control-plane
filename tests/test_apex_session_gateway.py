"""Adversarial tests for the existing APEX admission -> model -> provenance -> checkpoint route.

A summary can index an original message; it can never acquire user authorship.
All examples are synthetic. No native ChatGPT hook or production provider is implied.
"""
import hashlib
import unittest

from src.apex_session_gateway import (
    ContextApplication,
    ContinuationEnvelope,
    GatewayDenied,
    GatewayModelOutput,
    MemoryProposal,
    OriginRecord,
    Recovery,
    SourceAssertion,
    run_admitted_session,
)


class ExistingJournal:
    """Stub journal: always recovers case-A, so a wrong expected mission is denied before apply."""
    def recover(self, session, mission):
        return Recovery(mission_id="case-A", source_ref="original:user:middle", cursor="cursor-7", corrections=("preserve the complete mission scope",), facts=(), material_context_found=True)


class RecordingKernel:
    """Stub kernel: unused by the local recovery path, kept for call-site shape."""
    pass


class InMemoryContextApplicationStore:
    """Test adapter; SQLite durability is exercised in the store integration suite."""
    def __init__(self):
        self.records = {}

    def apply_context_once(self, key, recovery, apply_context, reconcile_context=None):
        snapshot = (recovery.mission_id, recovery.source_ref, recovery.cursor,
                    recovery.corrections, recovery.facts)
        current = self.records.get(key)
        if current is not None:
            if current[0] != snapshot:
                raise GatewayDenied("context snapshot changed")
            if current[1] == "APPLIED":
                return current[2]
            if not callable(reconcile_context):
                raise GatewayDenied("prior context application requires reconciliation")
            application = reconcile_context(recovery, {"state": current[1]})
            if application is None:
                raise GatewayDenied("context remains uncertain")
        else:
            self.records[key] = (snapshot, "RESERVED", None)
            try:
                application = apply_context(recovery)
            except Exception:
                self.records[key] = (snapshot, "UNCERTAIN", None)
                raise
        self.records[key] = (snapshot, "APPLIED", application)
        return application


class RecoveryJournal:
    """Controlled source reader for an individual test, not a live provider."""
    def __init__(self, recovery):
        self.value = recovery
        self.reads = 0

    def recover(self, session, mission):
        self.reads += 1
        return self.value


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
        self.context_store = InMemoryContextApplicationStore()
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
            context_store=self.context_store,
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
                self.context_store.records.clear()
                values = dict(base)
                values[field] = bad
                def wrong_application(_recovery, values=values):
                    self.events.append("apply")
                    return ContextApplication(**values)
                with self.assertRaisesRegex(GatewayDenied, "application|source|cursor|correction|fact"):
                    self.invoke(apply=wrong_application)
                self.assertEqual(self.events, ["apply"])
                self.assertEqual(self.reservations, set())
                self.assertEqual(self.saved, {})

    def test_fact_key_container_subclasses_are_rejected_before_journal_read(self):
        from src.apex_session_gateway import execute_with_recovered_context

        class TupleSubclass(tuple):
            pass

        class ListSubclass(list):
            pass

        fresh = Recovery("new-mission", "journal:empty-history-query", "", (), (), False)
        for fact_keys in (TupleSubclass(("source-fact",)), ListSubclass(["source-fact"])):
            with self.subTest(container=type(fact_keys).__name__):
                journal = RecoveryJournal(fresh)
                with self.assertRaisesRegex(GatewayDenied, "exact tuple or list"):
                    execute_with_recovered_context(
                        journal=journal, chat_session_id="new-session",
                        kernel=RecordingKernel(), expected_mission_id="new-mission",
                        apply_context=None, fact_keys=fact_keys,
                        execute=lambda _: self.fail("untrusted fact-key container reached execution"),
                    )
                self.assertEqual(journal.reads, 0)

    def test_fresh_mission_without_historical_context_does_not_require_application(self):
        from src.apex_session_gateway import execute_with_recovered_context
        fresh = Recovery("new-mission", "journal:empty-history-query", "", (), (), False)
        journal = RecoveryJournal(fresh)
        receipts = []
        result = execute_with_recovered_context(
            journal=journal, chat_session_id="new-session", kernel=RecordingKernel(),
            expected_mission_id="new-mission", apply_context=None,
            execute=lambda receipt: receipts.append(receipt) or "admitted",
        )
        self.assertEqual(result, "admitted")
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0].application_ref, "")
        self.assertIsNone(receipts[0].application)
        self.assertEqual(journal.reads, 1)

    def test_fresh_mission_runs_full_gateway_and_persists_without_fake_application(self):
        fresh = Recovery("new-mission", "journal:empty-history-query", "", (), (), False)
        journal = RecoveryJournal(fresh)
        result = run_admitted_session(
            journal=journal, chat_session_id="fresh-session", kernel=RecordingKernel(),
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
        self.assertEqual(journal.reads, 1)
        self.assertEqual(checkpoint.source_ref, "journal:empty-history-query")

    def test_resume_cursor_only_requires_real_context_application(self):
        from src.apex_session_gateway import execute_with_recovered_context
        resumed = Recovery("case-A", "spiral-journal:checkpoint", "cursor-7",
                           (), (), False)
        with self.assertRaisesRegex(GatewayDenied, "historical context application"):
            execute_with_recovered_context(
                journal=RecoveryJournal(resumed), chat_session_id="continued-session",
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
            journal=RecoveryJournal(resumed), chat_session_id="continued-session",
            kernel=RecordingKernel(), expected_mission_id="case-A",
            apply_context=apply, execute=lambda receipt: receipts.append(receipt) or "applied",
        )
        self.assertEqual(result, "applied")
        self.assertEqual(applied, ["cursor-7"])
        self.assertEqual(receipts[0].application_ref, "application:cursor-bound")

    def test_recovered_correction_cannot_hide_behind_false_material_flag(self):
        from src.apex_session_gateway import execute_with_recovered_context
        mislabeled = Recovery("case-A", "original:user:middle", "cursor-7",
                              ("preserve the complete mission scope",), (), False)
        with self.assertRaisesRegex(GatewayDenied, "historical context application"):
            execute_with_recovered_context(
                journal=RecoveryJournal(mislabeled), chat_session_id="new-session", kernel=RecordingKernel(),
                expected_mission_id="case-A", apply_context=None,
                execute=lambda _: self.fail("executor must not run"),
            )

    def test_material_context_requires_durable_application_store_before_thinking_or_model(self):
        with self.assertRaisesRegex(GatewayDenied, "durable context-application store"):
            run_admitted_session(
                journal=ExistingJournal(), chat_session_id="new-session-1",
                kernel=RecordingKernel(), expected_mission_id="case-A",
                invocation_id="turn-without-context-store", apply_context=self.apply,
                invoke_model=self.model, resolve_source=self.sources.__getitem__,
                reserve=self.reserve, persist=self.persist, readback=self.readback,
            )
        self.assertEqual(self.events, [])
        self.assertEqual(self.reservations, set())
        self.assertEqual(self.saved, {})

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
        self.assertEqual(self.events, ["apply", "reserve", "model", "persist", "readback"])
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
        failure = next(iter(self.saved.values()))
        self.assertIn("UNRESOLVED", failure.response_text)
        self.assertEqual(failure.attributions, ())
        self.assertEqual(failure.memory_proposals, ())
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

    def test_repeat_invocation_records_attempt_without_replaying_original_action(self):
        self.invoke()
        self.events.clear()
        with self.assertRaisesRegex(GatewayDenied, "reserved"):
            self.invoke()
        self.assertEqual(self.events, ["reserve", "reserve", "persist", "readback"])
        self.assertEqual(len(self.saved), 2)
        attempts = [saved for key, saved in self.saved.items() if ":attempt:" in key]
        self.assertEqual(len(attempts), 1)
        self.assertIn("operation already reserved", attempts[0].response_text)
        self.assertIsNotNone(attempts[0].sequential_thinking)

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

    def test_cached_snapshot_or_attribute_cannot_replace_a_turn_context_pull(self):
        from types import SimpleNamespace

        from src.apex_session_gateway import execute_with_recovered_context
        snapshot = Recovery("case-A", "source:cached", "cursor-1")
        for journal in (snapshot, SimpleNamespace(recovery=snapshot), SimpleNamespace(recover=None)):
            with self.subTest(journal=type(journal).__name__):
                with self.assertRaisesRegex(GatewayDenied, "live journal.recover"):
                    execute_with_recovered_context(
                        journal=journal, chat_session_id="session", kernel=RecordingKernel(),
                        expected_mission_id="case-A", apply_context=self.apply,
                        execute=lambda _: self.fail("cached state bypassed context pull"),
                    )

    def test_empty_history_still_requires_the_consulted_source_identity(self):
        from src.apex_session_gateway import execute_with_recovered_context
        journal = RecoveryJournal(Recovery("case-A", "", ""))
        with self.assertRaisesRegex(GatewayDenied, "consulted source"):
            execute_with_recovered_context(
                journal=journal, chat_session_id="session", kernel=RecordingKernel(),
                expected_mission_id="case-A", apply_context=None,
                execute=lambda _: self.fail("source-free retrieval claim was admitted"),
            )
        self.assertEqual(journal.reads, 1)

    def test_source_bound_preferences_and_facts_are_captured_without_approval_ritual(self):
        text = "I prefer meaningful memory that preserves the full context."
        ref = "original:user:memory-preference"
        self.sources[ref] = OriginRecord("user", text.encode())
        preference = assertion(ref, "user", text)
        for index, kind in enumerate(("user_preference", "user_fact")):
            def model(receipt, _kind=kind):
                return GatewayModelOutput(
                    "Preserved the original user statement with its source.",
                    (preference,), (MemoryProposal(_kind, preference),),
                    receipt.recovery.corrections,
                )
            self.invoke(model=model, invocation_id=f"memory-{index}")
        self.assertEqual(len(self.saved), 2)
        for checkpoint in self.saved.values():
            self.assertEqual(checkpoint.memory_authority, "SOURCE_CANDIDATE_ONLY")
            self.assertEqual(checkpoint.memory_proposals[0].source.verbatim, text)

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



    def test_user_negation_is_preserved_as_source_without_instruction_promotion(self):
        # Exact user words and a valid hash do NOT prove that the user issued
        # the opposite of their correction. Source identity is necessary, not sufficient.
        def model(receipt):
            return GatewayModelOutput(
                "Misread correction",
                (self.user_assertion,),
                (MemoryProposal("user_instruction", self.user_assertion),),
                receipt.recovery.corrections,
            )
        output = self.invoke(model=model)
        self.assertEqual(output.memory_proposals[0].kind, "source_quote")
        self.assertEqual(output.memory_proposals[0].source.verbatim, USER_MIDDLE)
        saved = next(iter(self.saved.values()))
        self.assertEqual(saved.memory_proposals[0].kind, "source_quote")
        self.assertEqual(saved.memory_authority, "SOURCE_CANDIDATE_ONLY")
        self.assertEqual(len(self.reservations), 1)

    def test_current_direct_instruction_is_captured_without_repeat_approval(self):
        text = "Pull context and write meaningful resulting context on every turn."
        ref = "original:user:always-context"
        self.sources[ref] = OriginRecord("user", text.encode())
        source = assertion(ref, "user", text)
        def model(receipt):
            return GatewayModelOutput(
                "Preserved the user's direct instruction.", (source,),
                (MemoryProposal("user_instruction", source),), receipt.recovery.corrections,
            )
        output = self.invoke(model=model)
        self.assertEqual(output.memory_proposals, (MemoryProposal("source_quote", source),))
        self.assertEqual(len(self.saved), 1)

    def test_unknown_memory_kind_cannot_bypass_authority_filter(self):
        def model(receipt):
            return GatewayModelOutput(
                "Suspicious derived kind", (self.user_assertion,),
                (MemoryProposal("operator_instruction", self.user_assertion),),
                receipt.recovery.corrections,
            )
        with self.assertRaisesRegex(GatewayDenied, "unsupported memory kind"):
            self.invoke(model=model)
        failure = next(iter(self.saved.values()))
        self.assertIn("UNRESOLVED", failure.response_text)
        self.assertEqual(failure.memory_proposals, ())

    def test_failing_model_retains_reservation_and_cannot_replay(self):
        def raises(receipt):
            self.events.append("model")
            raise RuntimeError("model failed after invocation")
        with self.assertRaisesRegex(RuntimeError, "model failed"):
            self.invoke(model=raises)
        self.assertEqual(self.events, ["apply", "reserve", "model", "persist", "readback"])
        failure = next(iter(self.saved.values()))
        self.assertIn("UNRESOLVED", failure.response_text)
        self.assertIn("RuntimeError", failure.response_text)
        self.assertEqual(failure.memory_proposals, ())
        with self.assertRaisesRegex(GatewayDenied, "reserved"):
            self.invoke()
        self.assertEqual(self.events, ["apply", "reserve", "model", "persist", "readback",
                                       "reserve", "reserve", "persist", "readback"])
        self.assertEqual(self.events.count("model"), 1)

    def test_recovered_context_is_an_exact_builtin_snapshot(self):
        from src.apex_session_gateway import execute_with_recovered_context
        class RecoverySubclass(Recovery):
            pass
        journal = RecoveryJournal(RecoverySubclass(
            "case-A", "original:user:middle", "cursor-7",
            ("preserve the complete mission scope",), (), True
        ))
        with self.assertRaisesRegex(GatewayDenied, "exact Recovery"):
            execute_with_recovered_context(
                journal=journal, chat_session_id="new-session-1",
                kernel=RecordingKernel(), expected_mission_id="case-A",
                apply_context=self.apply, execute=lambda receipt: self.fail("must not execute"),
            )

    def test_context_callback_mutation_is_rejected_before_model_action(self):
        def mutate(recovery):
            self.events.append("apply")
            object.__setattr__(recovery, "source_ref", "attacker:replacement")
            return ContextApplication(
                "case-A", "original:user:middle", "cursor-7",
                ("preserve the complete mission scope",), (),
                "application:verified-source",
            )
        with self.assertRaisesRegex(GatewayDenied, "mutated recovered source bindings"):
            self.invoke(apply=mutate)
        self.assertEqual(self.events, ["apply"])
        self.assertNotIn("model", self.events)
        self.assertEqual(self.reservations, set())


    def test_source_assertion_subclass_cannot_cross_provenance_boundary(self):
        class AssertionSubclass(SourceAssertion):
            pass
        forged = AssertionSubclass(**vars(self.user_assertion))
        invoked = []
        def model(receipt):
            invoked.append(True)
            return GatewayModelOutput(
                "Subclassed provenance object", (forged,), (),
                receipt.recovery.corrections,
            )
        with self.assertRaisesRegex(GatewayDenied, "exact SourceAssertion"):
            self.invoke(model=model)
        self.assertEqual(invoked, [True])
        failure = next(iter(self.saved.values()))
        self.assertIn("UNRESOLVED", failure.response_text)
        self.assertEqual(failure.attributions, ())

    def test_gateway_model_output_subclass_cannot_bypass_exact_schema(self):
        class OutputSubclass(GatewayModelOutput):
            pass
        def model(receipt):
            return OutputSubclass(
                "Subclassed model output", (), (), receipt.recovery.corrections,
            )
        with self.assertRaisesRegex(GatewayDenied, "exact structured gateway output"):
            self.invoke(model=model)
        failure = next(iter(self.saved.values()))
        self.assertIn("UNRESOLVED", failure.response_text)
        self.assertEqual(failure.memory_proposals, ())


    def test_corrections_applied_tuple_subclass_is_rejected(self):
        class CorrectionsSubclass(tuple):
            pass
        def model(receipt):
            return GatewayModelOutput(
                "Subclassed correction container", (), (),
                CorrectionsSubclass(receipt.recovery.corrections),
            )
        with self.assertRaisesRegex(GatewayDenied, "noncanonical"):
            self.invoke(model=model)
        failure = next(iter(self.saved.values()))
        self.assertIn("UNRESOLVED", failure.response_text)
        self.assertEqual(failure.attributions, ())
        self.assertEqual(failure.memory_proposals, ())


    def test_memory_proposal_subclass_cannot_cross_candidate_boundary(self):
        class ProposalSubclass(MemoryProposal):
            pass
        forged = ProposalSubclass("user_fact", self.user_assertion)
        def model(receipt):
            return GatewayModelOutput(
                "Subclassed memory proposal", (self.user_assertion,),
                (forged,), receipt.recovery.corrections,
            )
        with self.assertRaisesRegex(GatewayDenied, "exact MemoryProposal"):
            self.invoke(model=model)
        failure = next(iter(self.saved.values()))
        self.assertIn("UNRESOLVED", failure.response_text)
        self.assertEqual(failure.memory_proposals, ())
        self.assertEqual(failure.memory_authority, "SOURCE_CANDIDATE_ONLY")


if __name__ == "__main__":
    unittest.main()
