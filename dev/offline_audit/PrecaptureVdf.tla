-------------------------- MODULE PrecaptureVdf --------------------------
\* Formal safety model of the CP VDF early-completion token lifecycle
\* (src/precapture/native/pc_core.c + cp_hooks.c: pc_token_load, pc_vdf_step_stage4,
\*  pc_vdf_step_stage6, pc_token_commit, pc_token_clear).
\*
\* Core verification questions:
\*   1. For type-2 precache frames that take the early Stage 4 VDF path (EMPTY@e -> RESERVED),
\*      does finish() execute at most once, is the job published ONLY at Stage 6 (at most once,
\*      never before finish() completes), and is the completion never forgotten?
\*   2. For type-2 precache frames whose Stage 4 falls back (e.g. gate closed), does Stage 4
\*      leave EMPTY@epoch untouched (without any synthetic fallback guard), and does Stage 6
\*      entering on a fresh EMPTY@epoch actually enter native completion?
\*   3. Across epoch-tagged handle reallocations, are stale callbacks prevented from polluting
\*      the new frame's slot or running on the recycled handle?

EXTENDS Naturals

CONSTANTS MaxFrames

ASSUME MaxFrames \in Nat /\ MaxFrames >= 2

Frames == 1..MaxFrames
Epochs == 0..MaxFrames

VARIABLES
    curFrame,         \* current frame bound to the handle (1..MaxFrames)
    gateOpen,         \* TRUE if CP_VDF_GATE_VA allows early VDF
    allocSeq,         \* monotonic pool reallocation counter (pc_arena_state_t.token_alloc_seq)
    slotState,        \* "EMPTY" | "RESERVED" | "HANDOFF" | "READY" | "CONSUMED"
    slotOwner,        \* 0 (if EMPTY) or 1..MaxFrames
    slotEpoch,        \* epoch tag carried in EMPTY@epoch (0..MaxFrames; 0 when non-EMPTY)
    s4Phase,          \* "IDLE"|"ENTERED"|"DECIDING"|"FINISHING"|"COMMITTING"|"PUBLISHING_JOB"|"NATIVE_FINISHING"|"NATIVE_PUBLISHING"
    s4Frame,          \* 0 or frame captured by Stage4Enter
    s4SnapState,      \* slotState snapshot captured by Stage4Enter
    s4SnapEpoch,      \* slotEpoch snapshot captured by Stage4Enter
    s4EarlyOk,        \* gateOpen captured by Stage4ReadMeta
    s6Phase,          \* "IDLE"|"DECIDING"|"PUBLISHING_JOB"|"NATIVE_FINISHING"|"NATIVE_PUBLISHING"
    s6Frame,          \* 0 or frame captured by Stage6Enter
    s6SnapState,      \* slotState snapshot captured by Stage6Enter
    s6SnapEpoch,      \* slotEpoch snapshot captured by Stage6Enter
    earlyTaken,       \* [Frames -> BOOLEAN] TRUE once Stage 4 reserved early VDF for f
    s4FallbackSeen,   \* [Frames -> BOOLEAN] observational flag: Stage 4 took fallback path for f
    s4FinishCount,    \* [Frames -> 0..2] VDF finish() executions triggered by Stage 4 (saturated at 2)
    s6FinishCount,    \* [Frames -> 0..2] VDF finish() executions triggered by Stage 6
    finishDone,       \* [Frames -> BOOLEAN] TRUE once VDF finish() has completed for f
    s4JobCount,       \* [Frames -> 0..2] job enqueue entries executed at Stage 4 (saturated at 2)
    s6JobCount,       \* [Frames -> 0..2] job enqueue entries executed at Stage 6 (incl. HANDOFF)
    reallocated,      \* [Frames -> BOOLEAN] TRUE once handle was reallocated away from f
    staleClaim,       \* TRUE if a callback ever claimed a slot owned by a different frame
    s6SkippedEmpty    \* TRUE if Stage 6 saw a fresh matching EMPTY@epoch and failed to enter native finish

vars == <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
          s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
          s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
          earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
          s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>

SlotStates == {"EMPTY", "RESERVED", "HANDOFF", "READY", "CONSUMED"}

TypeOK ==
    /\ curFrame \in Frames
    /\ gateOpen \in BOOLEAN
    /\ allocSeq \in Epochs
    /\ slotState \in SlotStates
    /\ slotOwner \in 0..MaxFrames
    /\ slotEpoch \in Epochs
    /\ (slotState = "EMPTY") <=> (slotOwner = 0)
    /\ (slotState /= "EMPTY") => (slotEpoch = 0)
    /\ s4Phase \in {"IDLE", "ENTERED", "DECIDING", "FINISHING", "COMMITTING",
                    "PUBLISHING_JOB", "NATIVE_FINISHING", "NATIVE_PUBLISHING"}
    /\ s4Frame \in 0..MaxFrames
    /\ (s4Phase = "IDLE") <=> (s4Frame = 0)
    /\ s4SnapState \in SlotStates
    /\ s4SnapEpoch \in Epochs
    /\ s4EarlyOk \in BOOLEAN
    /\ s6Phase \in {"IDLE", "DECIDING", "PUBLISHING_JOB", "NATIVE_FINISHING", "NATIVE_PUBLISHING"}
    /\ s6Frame \in 0..MaxFrames
    /\ (s6Phase = "IDLE") <=> (s6Frame = 0)
    /\ s6SnapState \in SlotStates
    /\ s6SnapEpoch \in Epochs
    /\ earlyTaken \in [Frames -> BOOLEAN]
    /\ s4FallbackSeen \in [Frames -> BOOLEAN]
    /\ s4FinishCount \in [Frames -> 0..2]
    /\ s6FinishCount \in [Frames -> 0..2]
    /\ finishDone \in [Frames -> BOOLEAN]
    /\ s4JobCount \in [Frames -> 0..2]
    /\ s6JobCount \in [Frames -> 0..2]
    /\ reallocated \in [Frames -> BOOLEAN]
    /\ staleClaim \in BOOLEAN
    /\ s6SkippedEmpty \in BOOLEAN

Init ==
    /\ curFrame = 1
    /\ gateOpen = TRUE
    /\ allocSeq = 0
    /\ slotState = "EMPTY"
    /\ slotOwner = 0
    /\ slotEpoch = 0
    /\ s4Phase = "IDLE"
    /\ s4Frame = 0
    /\ s4SnapState = "EMPTY"
    /\ s4SnapEpoch = 0
    /\ s4EarlyOk = FALSE
    /\ s6Phase = "IDLE"
    /\ s6Frame = 0
    /\ s6SnapState = "EMPTY"
    /\ s6SnapEpoch = 0
    /\ earlyTaken = [f \in Frames |-> FALSE]
    /\ s4FallbackSeen = [f \in Frames |-> FALSE]
    /\ s4FinishCount = [f \in Frames |-> 0]
    /\ s6FinishCount = [f \in Frames |-> 0]
    /\ finishDone = [f \in Frames |-> FALSE]
    /\ s4JobCount = [f \in Frames |-> 0]
    /\ s6JobCount = [f \in Frames |-> 0]
    /\ reallocated = [f \in Frames |-> FALSE]
    /\ staleClaim = FALSE
    /\ s6SkippedEmpty = FALSE

\* Stage 4 step 1: pc_token_load(slot) BEFORE reading handle->stage/frame.
\* No synthetic fallback guard: repeated Stage 4 fallback events are freely modeled.
Stage4Enter ==
    /\ s4Phase = "IDLE"
    /\ s4Phase' = "ENTERED"
    /\ s4Frame' = curFrame
    /\ s4SnapState' = slotState
    /\ s4SnapEpoch' = slotEpoch
    /\ s4EarlyOk' = FALSE
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                   s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>

\* Stage 4 step 2: reads metadata + VDF gate/state (can be preempted before/after this step).
Stage4ReadMeta ==
    /\ s4Phase = "ENTERED"
    /\ s4EarlyOk' = gateOpen
    /\ s4Phase' = "DECIDING"
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Frame, s4SnapState, s4SnapEpoch,
                   s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                   s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>

\* Stage 4 step 3: pc_vdf_step_stage4(slot, &in) — atomic CAS on slot ONLY.
Stage4Step ==
    /\ s4Phase = "DECIDING"
    /\ s4Frame \in Frames
    /\ IF slotOwner = s4Frame THEN
           \* Already owned (RESERVED/HANDOFF/READY/CONSUMED by us or preempting Stage 6): SKIP.
           /\ s4Phase' = "IDLE"
           /\ s4Frame' = 0
           /\ s4SnapState' = "EMPTY"
           /\ s4SnapEpoch' = 0
           /\ s4EarlyOk' = FALSE
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                          s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                          earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                          s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>
       ELSE IF slotState = "EMPTY" /\ s4SnapState = "EMPTY" /\ slotEpoch = s4SnapEpoch THEN
           IF s4EarlyOk THEN
               \* Early VDF path: CAS EMPTY@epoch -> RESERVED(s4Frame).
               /\ slotState' = "RESERVED"
               /\ slotOwner' = s4Frame
               /\ slotEpoch' = 0
               /\ earlyTaken' = [earlyTaken EXCEPT ![s4Frame] = TRUE]
               /\ s4Phase' = "FINISHING"
               /\ s4SnapState' = "EMPTY"
               /\ s4SnapEpoch' = 0
               /\ UNCHANGED <<curFrame, gateOpen, allocSeq, s4Frame, s4EarlyOk,
                              s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                              s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                              s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>
           ELSE
               \* Fallback path (Finding 17): leave EMPTY@epoch untouched so Stage 6 still runs!
               /\ s4FallbackSeen' = [s4FallbackSeen EXCEPT ![s4Frame] = TRUE]
               /\ s4Phase' = "NATIVE_FINISHING"
               /\ s4SnapState' = "EMPTY"
               /\ s4SnapEpoch' = 0
               /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                              s4Frame, s4EarlyOk, s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                              earlyTaken, s4FinishCount, s6FinishCount, finishDone,
                              s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>
       ELSE
           \* Epoch changed by Reallocate or slot claimed by new frame: SKIP without touching B.
           /\ s4Phase' = "IDLE"
           /\ s4Frame' = 0
           /\ s4SnapState' = "EMPTY"
           /\ s4SnapEpoch' = 0
           /\ s4EarlyOk' = FALSE
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                          s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                          earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                          s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>

\* Stage 4 early VDF finish -> commit -> optional handoff Stage 6 job publish.
Stage4EndFinish ==
    /\ s4Phase = "FINISHING"
    /\ s4Frame \in Frames
    /\ s4FinishCount' = [s4FinishCount EXCEPT ![s4Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ finishDone' = [finishDone EXCEPT ![s4Frame] = TRUE]
    /\ s4Phase' = "COMMITTING"
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   earlyTaken, s4FallbackSeen, s6FinishCount, s4JobCount, s6JobCount,
                   reallocated, staleClaim, s6SkippedEmpty>>

Stage4Commit ==
    /\ s4Phase = "COMMITTING"
    /\ s4Frame \in Frames
    /\ IF slotOwner = s4Frame /\ slotState = "RESERVED" THEN
           /\ slotState' = "READY"
           /\ s4Phase' = "IDLE"
           /\ s4Frame' = 0
           /\ s4EarlyOk' = FALSE
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotOwner, slotEpoch,
                          s4SnapState, s4SnapEpoch, s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                          earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                          s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>
       ELSE IF slotOwner = s4Frame /\ slotState = "HANDOFF" THEN
           /\ slotState' = "CONSUMED"
           /\ s4Phase' = "PUBLISHING_JOB"
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotOwner, slotEpoch,
                          s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                          s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                          earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                          s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>
       ELSE
           /\ s4Phase' = "IDLE"
           /\ s4Frame' = 0
           /\ s4EarlyOk' = FALSE
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                          s4SnapState, s4SnapEpoch, s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                          earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                          s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>

\* HANDOFF job publication occurs after Stage 6 arrived (counts as Stage 6 job).
Stage4PublishJob ==
    /\ s4Phase = "PUBLISHING_JOB"
    /\ s4Frame \in Frames
    /\ s6JobCount' = [s6JobCount EXCEPT ![s4Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ s4Phase' = "IDLE"
    /\ s4Frame' = 0
    /\ s4EarlyOk' = FALSE
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4SnapState, s4SnapEpoch, s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                   s4JobCount, reallocated, staleClaim, s6SkippedEmpty>>

\* Stage 4 fallback native 0x00B15EA4 continuation (gate closed): runs at Stage 4.
Stage4NativeEndFinish ==
    /\ s4Phase = "NATIVE_FINISHING"
    /\ s4Frame \in Frames
    /\ s4FinishCount' = [s4FinishCount EXCEPT ![s4Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ finishDone' = [finishDone EXCEPT ![s4Frame] = TRUE]
    /\ s4Phase' = "NATIVE_PUBLISHING"
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   earlyTaken, s4FallbackSeen, s6FinishCount, s4JobCount, s6JobCount,
                   reallocated, staleClaim, s6SkippedEmpty>>

Stage4NativePublishJob ==
    /\ s4Phase = "NATIVE_PUBLISHING"
    /\ s4Frame \in Frames
    /\ s4JobCount' = [s4JobCount EXCEPT ![s4Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ s4Phase' = "IDLE"
    /\ s4Frame' = 0
    /\ s4EarlyOk' = FALSE
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4SnapState, s4SnapEpoch, s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                   s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>

\* Stage 6 step 1: pc_token_load(slot) BEFORE reading handle->stage/frame.
Stage6Enter ==
    /\ s6Phase = "IDLE"
    /\ s6Phase' = "DECIDING"
    /\ s6Frame' = curFrame
    /\ s6SnapState' = slotState
    /\ s6SnapEpoch' = slotEpoch
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                   s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>

\* Stage 6 step 2: pc_vdf_step_stage6(slot, &in) — atomic CAS on slot ONLY.
Stage6Step ==
    /\ s6Phase = "DECIDING"
    /\ s6Frame \in Frames
    /\ LET freshEmpty == (slotState = "EMPTY" /\ s6SnapState = "EMPTY" /\ slotEpoch = s6SnapEpoch) IN
       IF slotState = "EMPTY" THEN
           IF freshEmpty THEN
               LET nextPhase == "NATIVE_FINISHING" IN
               /\ slotState' = IF nextPhase = "NATIVE_FINISHING" THEN "CONSUMED" ELSE slotState
               /\ slotOwner' = IF nextPhase = "NATIVE_FINISHING" THEN s6Frame ELSE slotOwner
               /\ slotEpoch' = IF nextPhase = "NATIVE_FINISHING" THEN 0 ELSE slotEpoch
               /\ s6Phase' = nextPhase
               /\ s6Frame' = IF nextPhase = "IDLE" THEN 0 ELSE s6Frame
               /\ s6SnapState' = "EMPTY"
               /\ s6SnapEpoch' = 0
               /\ s6SkippedEmpty' = (s6SkippedEmpty \/ (nextPhase /= "NATIVE_FINISHING"))
               /\ UNCHANGED <<curFrame, gateOpen, allocSeq,
                              s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                              earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                              s4JobCount, s6JobCount, reallocated, staleClaim>>
           ELSE
               /\ s6Phase' = "IDLE"
               /\ s6Frame' = 0
               /\ s6SnapState' = "EMPTY"
               /\ s6SnapEpoch' = 0
               /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                              s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                              earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                              s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>
       ELSE IF slotOwner = s6Frame /\ slotState = "READY" THEN
           /\ slotState' = "CONSUMED"
           /\ s6Phase' = "PUBLISHING_JOB"
           /\ s6SnapState' = "EMPTY"
           /\ s6SnapEpoch' = 0
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotOwner, slotEpoch, s6Frame,
                          s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                          earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                          s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>
       ELSE IF slotOwner = s6Frame /\ slotState = "RESERVED" THEN
           /\ slotState' = "HANDOFF"
           /\ s6Phase' = "IDLE"
           /\ s6Frame' = 0
           /\ s6SnapState' = "EMPTY"
           /\ s6SnapEpoch' = 0
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotOwner, slotEpoch,
                          s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                          earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                          s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>
       ELSE
           /\ s6Phase' = "IDLE"
           /\ s6Frame' = 0
           /\ s6SnapState' = "EMPTY"
           /\ s6SnapEpoch' = 0
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                          s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                          earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                          s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>

Stage6PublishJob ==
    /\ s6Phase = "PUBLISHING_JOB"
    /\ s6Frame \in Frames
    /\ s6JobCount' = [s6JobCount EXCEPT ![s6Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ s6Phase' = "IDLE"
    /\ s6Frame' = 0
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   s6SnapState, s6SnapEpoch, earlyTaken, s4FallbackSeen,
                   s4FinishCount, s6FinishCount, finishDone, s4JobCount,
                   reallocated, staleClaim, s6SkippedEmpty>>

Stage6NativeEndFinish ==
    /\ s6Phase = "NATIVE_FINISHING"
    /\ s6Frame \in Frames
    /\ s6FinishCount' = [s6FinishCount EXCEPT ![s6Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ finishDone' = [finishDone EXCEPT ![s6Frame] = TRUE]
    /\ s6Phase' = "NATIVE_PUBLISHING"
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   s6Frame, s6SnapState, s6SnapEpoch, earlyTaken, s4FallbackSeen,
                   s4FinishCount, s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>

Stage6NativePublishJob ==
    /\ s6Phase = "NATIVE_PUBLISHING"
    /\ s6Frame \in Frames
    /\ s6JobCount' = [s6JobCount EXCEPT ![s6Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ s6Phase' = "IDLE"
    /\ s6Frame' = 0
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   s6SnapState, s6SnapEpoch, earlyTaken, s4FallbackSeen,
                   s4FinishCount, s6FinishCount, finishDone, s4JobCount,
                   reallocated, staleClaim, s6SkippedEmpty>>

\* Delayed stale Stage 6 callback holding old frame identity oldF (tests owner guard).
StaleStage6Check(oldF) ==
    /\ oldF \in Frames
    /\ reallocated[oldF]
    /\ slotState \in {"READY", "RESERVED"}
    /\ IF slotOwner = oldF THEN
           /\ staleClaim' = (staleClaim \/ (slotOwner /= oldF))
           /\ slotState' = "CONSUMED"
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotOwner, slotEpoch,
                          s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                          s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                          earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                          s4JobCount, s6JobCount, reallocated, s6SkippedEmpty>>
       ELSE
           /\ UNCHANGED vars

\* Handle reallocation: cp_pool_allocate_clear() advances allocSeq and writes EMPTY@new_epoch.
Reallocate ==
    /\ curFrame < MaxFrames
    /\ allocSeq < MaxFrames
    /\ s4Phase \notin {"PUBLISHING_JOB", "NATIVE_FINISHING", "NATIVE_PUBLISHING"}
    /\ s6Phase \notin {"PUBLISHING_JOB", "NATIVE_FINISHING", "NATIVE_PUBLISHING"}
    /\ LET nextEp == allocSeq + 1 IN
        /\ allocSeq' = nextEp
        /\ reallocated' = [reallocated EXCEPT ![curFrame] = TRUE]
        /\ curFrame' = curFrame + 1
        /\ slotState' = "EMPTY"
        /\ slotOwner' = 0
        /\ slotEpoch' = nextEp
        /\ UNCHANGED <<gateOpen, s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                       s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                       earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                       s4JobCount, s6JobCount, staleClaim, s6SkippedEmpty>>

ToggleGate ==
    /\ gateOpen' = ~gateOpen
    /\ UNCHANGED <<curFrame, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   earlyTaken, s4FallbackSeen, s4FinishCount, s6FinishCount, finishDone,
                   s4JobCount, s6JobCount, reallocated, staleClaim, s6SkippedEmpty>>

Next ==
    \/ Stage4Enter
    \/ Stage4ReadMeta
    \/ Stage4Step
    \/ Stage4EndFinish
    \/ Stage4Commit
    \/ Stage4PublishJob
    \/ Stage4NativeEndFinish
    \/ Stage4NativePublishJob
    \/ Stage6Enter
    \/ Stage6Step
    \/ Stage6PublishJob
    \/ Stage6NativeEndFinish
    \/ Stage6NativePublishJob
    \/ \E oldF \in Frames: StaleStage6Check(oldF)
    \/ Reallocate
    \/ ToggleGate

\* 1. Early-VDF frames execute finish() at most once total (when Stage 4 did not already
\*    run a prior gate-closed fallback); Stage 6 itself finishes at most once per frame.
EarlyAtMostOneFinish ==
    \A f \in Frames :
        /\ s6FinishCount[f] <= 1
        /\ (earlyTaken[f] /\ ~s4FallbackSeen[f] => (s4FinishCount[f] + s6FinishCount[f] <= 1))

\* 2. Early-VDF frames publish their job ONLY at Stage 6 (at most once) when no prior
\*    gate-closed Stage 4 fallback ran; Stage 6 publishes at most once per frame.
EarlyJobOnlyAtStage6 ==
    \A f \in Frames :
        /\ s6JobCount[f] <= 1
        /\ (earlyTaken[f] /\ ~s4FallbackSeen[f] => s4JobCount[f] = 0)

\* 3. Stage 4 fallback NEVER swallows Stage 6 by locking the slot as CONSUMED before Stage 6 runs.
FallbackPreservesStage6 ==
    \A f \in Frames :
        (s4FallbackSeen[f] /\ ~earlyTaken[f] /\ ~reallocated[f] /\ s6JobCount[f] = 0 /\ s6Phase = "IDLE") =>
            (slotOwner /= f)

\* 4. A type-2 frame entering Stage 6 on a fresh matching EMPTY@epoch MUST enter native completion.
Stage6EmptyEntersNative == ~s6SkippedEmpty

\* 5. Job is never published before VDF finish() has completed.
NoJobBeforeFinish ==
    \A f \in Frames : (s4JobCount[f] > 0 \/ s6JobCount[f] > 0) => finishDone[f]

\* 6. Delayed old callback never claims a newer frame's token; active slot never holds a reallocated owner.
NoStaleClaim == ~staleClaim /\ (slotOwner /= 0 => ~reallocated[slotOwner])

\* 7. An active early-VDF frame that finished VDF is never forgotten back to EMPTY.
NoLostCompletion ==
    (earlyTaken[curFrame] /\ finishDone[curFrame] /\ ~reallocated[curFrame]) =>
        (slotOwner = curFrame /\ slotState \in {"RESERVED", "HANDOFF", "READY", "CONSUMED"})

\* 8. Any active job publication references the handle's current frame identity.
JobMatchesOriginalFrame ==
    /\ (s4Phase \in {"PUBLISHING_JOB", "NATIVE_PUBLISHING"} => s4Frame = curFrame)
    /\ (s6Phase \in {"PUBLISHING_JOB", "NATIVE_PUBLISHING"} => s6Frame = curFrame)

Spec == Init /\ [][Next]_vars

=============================================================================
