-------------------------- MODULE PrecaptureVdf --------------------------
\* Formal safety model of the CP VDF early-completion token lifecycle
\* (src/precapture/native/pc_core.c + cp_hooks.c: pc_token_load, pc_vdf_step_stage4,
\*  pc_vdf_step_stage6, pc_token_commit, pc_token_clear).
\*
\* Core verification question:
\*   "When stage 4 (enter, metadata read, gate fallback, or reserve), stage 6 (enter,
\*    claim, handoff, or native finish), delayed stale callbacks, gate toggles, and
\*    epoch-tagged handle reallocation interleave across cores, does every type-2
\*    precache frame execute VDF finish() at most once, publish its job at most once
\*    and never before finish() completes, and prevent stale slot pollution?"
\*
\* Faithful unmerged commit points (matching C implementation 1:1):
\* - Stage4Enter (reads EMPTY@epoch + curFrame) -> Stage4ReadMeta (reads gateOpen)
\*   -> Stage4Step (atomic CAS on slot ONLY, without re-reading curFrame!)
\*   -> Stage4EndFinish -> Stage4Commit -> Stage4PublishJob (or Stage4Native*).
\* - Stage6Enter (reads slot@epoch + curFrame) -> Stage6Step (atomic CAS on slot ONLY)
\*   -> Stage6PublishJob (split from READY->CONSUMED!) or Stage6NativeEndFinish -> Publish.
\* - Reallocate increments monotonic allocSeq and writes EMPTY@new_epoch (no ABA),
\*   and IS permitted during Stage4 ENTERED/DECIDING/FINISHING/COMMITTING and Stage6 DECIDING.
\* - Native pool-lifetime boundary (explicitly assumed in Reallocate): CP pool does not
\*   recycle a handle while stock native 0x00B15EA4 / 0x00B15EB3 is actively running on it.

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
    finishCount,      \* [Frames -> 0..2] VDF finish() executions per frame
    finishDone,       \* [Frames -> BOOLEAN] TRUE once VDF finish() has completed
    jobCount,         \* [Frames -> 0..2] job enqueue entries per frame
    reallocated,      \* [Frames -> BOOLEAN] TRUE once handle was reallocated away from f
    staleClaim        \* TRUE if a callback ever claimed a slot owned by a different frame

vars == <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
          s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
          s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
          finishCount, finishDone, jobCount, reallocated, staleClaim>>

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
    /\ finishCount \in [Frames -> 0..2]
    /\ finishDone \in [Frames -> BOOLEAN]
    /\ jobCount \in [Frames -> 0..2]
    /\ reallocated \in [Frames -> BOOLEAN]
    /\ staleClaim \in BOOLEAN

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
    /\ finishCount = [f \in Frames |-> 0]
    /\ finishDone = [f \in Frames |-> FALSE]
    /\ jobCount = [f \in Frames |-> 0]
    /\ reallocated = [f \in Frames |-> FALSE]
    /\ staleClaim = FALSE

\* Stage 4 step 1: pc_token_load(slot) BEFORE reading handle->stage/frame.
Stage4Enter ==
    /\ s4Phase = "IDLE"
    /\ s4Phase' = "ENTERED"
    /\ s4Frame' = curFrame
    /\ s4SnapState' = slotState
    /\ s4SnapEpoch' = slotEpoch
    /\ s4EarlyOk' = FALSE
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   finishCount, finishDone, jobCount, reallocated, staleClaim>>

\* Stage 4 step 2: reads metadata + VDF gate/state (can be preempted before/after this step!).
Stage4ReadMeta ==
    /\ s4Phase = "ENTERED"
    /\ s4EarlyOk' = gateOpen
    /\ s4Phase' = "DECIDING"
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Frame, s4SnapState, s4SnapEpoch,
                   s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   finishCount, finishDone, jobCount, reallocated, staleClaim>>

\* Stage 4 step 3: pc_vdf_step_stage4(slot, &in) — atomic CAS on slot ONLY (no curFrame check!).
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
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>
       ELSE IF slotState = "EMPTY" /\ s4SnapState = "EMPTY" /\ slotEpoch = s4SnapEpoch THEN
           \* Epoch matches! Atomically claim EMPTY@epoch -> RESERVED (early) or CONSUMED (fallback).
           /\ slotState' = IF s4EarlyOk THEN "RESERVED" ELSE "CONSUMED"
           /\ slotOwner' = s4Frame
           /\ slotEpoch' = 0
           /\ s4Phase' = IF s4EarlyOk THEN "FINISHING" ELSE "NATIVE_FINISHING"
           /\ s4SnapState' = "EMPTY"
           /\ s4SnapEpoch' = 0
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, s4Frame, s4EarlyOk,
                          s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>
       ELSE
           \* Epoch changed by Reallocate or slot claimed by new frame: SKIP without touching slot/B!
           /\ s4Phase' = "IDLE"
           /\ s4Frame' = 0
           /\ s4SnapState' = "EMPTY"
           /\ s4SnapEpoch' = 0
           /\ s4EarlyOk' = FALSE
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                          s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>

\* Stage 4 early VDF finish -> commit -> optional handoff job publish.
Stage4EndFinish ==
    /\ s4Phase = "FINISHING"
    /\ s4Frame \in Frames
    /\ finishCount' = [finishCount EXCEPT ![s4Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ finishDone' = [finishDone EXCEPT ![s4Frame] = TRUE]
    /\ s4Phase' = "COMMITTING"
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   jobCount, reallocated, staleClaim>>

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
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>
       ELSE IF slotOwner = s4Frame /\ slotState = "HANDOFF" THEN
           /\ slotState' = "CONSUMED"
           /\ s4Phase' = "PUBLISHING_JOB"
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotOwner, slotEpoch,
                          s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                          s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>
       ELSE
           \* PC_COMMIT_INVALIDATED (handle reallocated during finish): do not resurrect or re-run.
           /\ s4Phase' = "IDLE"
           /\ s4Frame' = 0
           /\ s4EarlyOk' = FALSE
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                          s4SnapState, s4SnapEpoch, s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>

Stage4PublishJob ==
    /\ s4Phase = "PUBLISHING_JOB"
    /\ s4Frame \in Frames
    /\ jobCount' = [jobCount EXCEPT ![s4Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ s4Phase' = "IDLE"
    /\ s4Frame' = 0
    /\ s4EarlyOk' = FALSE
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4SnapState, s4SnapEpoch, s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   finishCount, finishDone, reallocated, staleClaim>>

\* Stage 4 fallback native 0x00B15EA4 continuation (after claiming EMPTY@epoch -> CONSUMED).
Stage4NativeEndFinish ==
    /\ s4Phase = "NATIVE_FINISHING"
    /\ s4Frame \in Frames
    /\ finishCount' = [finishCount EXCEPT ![s4Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ finishDone' = [finishDone EXCEPT ![s4Frame] = TRUE]
    /\ s4Phase' = "NATIVE_PUBLISHING"
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   jobCount, reallocated, staleClaim>>

Stage4NativePublishJob ==
    /\ s4Phase = "NATIVE_PUBLISHING"
    /\ s4Frame \in Frames
    /\ jobCount' = [jobCount EXCEPT ![s4Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ s4Phase' = "IDLE"
    /\ s4Frame' = 0
    /\ s4EarlyOk' = FALSE
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4SnapState, s4SnapEpoch, s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   finishCount, finishDone, reallocated, staleClaim>>

\* Stage 6 step 1: pc_token_load(slot) BEFORE reading handle->stage/frame.
Stage6Enter ==
    /\ s6Phase = "IDLE"
    /\ s6Phase' = "DECIDING"
    /\ s6Frame' = curFrame
    /\ s6SnapState' = slotState
    /\ s6SnapEpoch' = slotEpoch
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   finishCount, finishDone, jobCount, reallocated, staleClaim>>

\* Stage 6 step 2: pc_vdf_step_stage6(slot, &in) — atomic CAS on slot ONLY.
Stage6Step ==
    /\ s6Phase = "DECIDING"
    /\ s6Frame \in Frames
    /\ IF slotState = "EMPTY" THEN
           IF s6SnapState = "EMPTY" /\ slotEpoch = s6SnapEpoch THEN
               /\ slotState' = "CONSUMED"
               /\ slotOwner' = s6Frame
               /\ slotEpoch' = 0
               /\ s6Phase' = "NATIVE_FINISHING"
               /\ s6SnapState' = "EMPTY"
               /\ s6SnapEpoch' = 0
               /\ UNCHANGED <<curFrame, gateOpen, allocSeq, s6Frame,
                              s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                              finishCount, finishDone, jobCount, reallocated, staleClaim>>
           ELSE
               /\ s6Phase' = "IDLE"
               /\ s6Frame' = 0
               /\ s6SnapState' = "EMPTY"
               /\ s6SnapEpoch' = 0
               /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                              s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                              finishCount, finishDone, jobCount, reallocated, staleClaim>>
       ELSE IF slotOwner = s6Frame /\ slotState = "READY" THEN
           \* Split READY -> CONSUMED from Stage6PublishJob!
           /\ slotState' = "CONSUMED"
           /\ s6Phase' = "PUBLISHING_JOB"
           /\ s6SnapState' = "EMPTY"
           /\ s6SnapEpoch' = 0
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotOwner, slotEpoch, s6Frame,
                          s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>
       ELSE IF slotOwner = s6Frame /\ slotState = "RESERVED" THEN
           /\ slotState' = "HANDOFF"
           /\ s6Phase' = "IDLE"
           /\ s6Frame' = 0
           /\ s6SnapState' = "EMPTY"
           /\ s6SnapEpoch' = 0
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotOwner, slotEpoch,
                          s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>
       ELSE
           \* HANDOFF/CONSUMED (duplicate Stage 6) or reallocated to different frame: SKIP.
           /\ s6Phase' = "IDLE"
           /\ s6Frame' = 0
           /\ s6SnapState' = "EMPTY"
           /\ s6SnapEpoch' = 0
           /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                          s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                          finishCount, finishDone, jobCount, reallocated, staleClaim>>

Stage6PublishJob ==
    /\ s6Phase = "PUBLISHING_JOB"
    /\ s6Frame \in Frames
    /\ jobCount' = [jobCount EXCEPT ![s6Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ s6Phase' = "IDLE"
    /\ s6Frame' = 0
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   s6SnapState, s6SnapEpoch, finishCount, finishDone, reallocated, staleClaim>>

Stage6NativeEndFinish ==
    /\ s6Phase = "NATIVE_FINISHING"
    /\ s6Frame \in Frames
    /\ finishCount' = [finishCount EXCEPT ![s6Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ finishDone' = [finishDone EXCEPT ![s6Frame] = TRUE]
    /\ s6Phase' = "NATIVE_PUBLISHING"
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   s6Frame, s6SnapState, s6SnapEpoch, jobCount, reallocated, staleClaim>>

Stage6NativePublishJob ==
    /\ s6Phase = "NATIVE_PUBLISHING"
    /\ s6Frame \in Frames
    /\ jobCount' = [jobCount EXCEPT ![s6Frame] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ s6Phase' = "IDLE"
    /\ s6Frame' = 0
    /\ UNCHANGED <<curFrame, gateOpen, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   s6SnapState, s6SnapEpoch, finishCount, finishDone, reallocated, staleClaim>>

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
                          finishCount, finishDone, jobCount, reallocated>>
       ELSE
           /\ UNCHANGED vars

\* Handle reallocation: cp_pool_allocate_clear() advances allocSeq and writes EMPTY@new_epoch.
\* Allowed during Stage4 ENTERED/DECIDING/FINISHING/COMMITTING and Stage6 DECIDING!
\* Explicit native pool-lifetime boundary: handle is not recycled while stock 0x00B15EA4 / 0x00B15EB3 runs.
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
                       finishCount, finishDone, jobCount, staleClaim>>

ToggleGate ==
    /\ gateOpen' = ~gateOpen
    /\ UNCHANGED <<curFrame, allocSeq, slotState, slotOwner, slotEpoch,
                   s4Phase, s4Frame, s4SnapState, s4SnapEpoch, s4EarlyOk,
                   s6Phase, s6Frame, s6SnapState, s6SnapEpoch,
                   finishCount, finishDone, jobCount, reallocated, staleClaim>>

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

\* 1. Every frame executes VDF finish() at most once across all early & fallback paths.
AtMostOneFinish == \A f \in Frames : finishCount[f] <= 1

\* 2. Job is never published before VDF finish() has completed.
NoJobBeforeFinish == \A f \in Frames : (jobCount[f] > 0) => finishDone[f]

\* 3. Delayed old callback never claims a newer frame's token; active slot never holds a reallocated owner.
NoStaleClaim == ~staleClaim /\ (slotOwner /= 0 => ~reallocated[slotOwner])

\* 4. An active (non-reallocated) frame that finished VDF is never forgotten back to EMPTY.
NoLostCompletion ==
    (finishDone[curFrame] /\ ~reallocated[curFrame]) =>
        (slotOwner = curFrame /\ slotState \in {"RESERVED", "HANDOFF", "READY", "CONSUMED"})

\* 5. Every frame publishes its job at most once.
NoDuplicateJob == \A f \in Frames : jobCount[f] <= 1

\* 6. Any active job publication references the handle's current frame identity.
JobMatchesOriginalFrame ==
    /\ (s4Phase \in {"PUBLISHING_JOB", "NATIVE_PUBLISHING"} => s4Frame = curFrame)
    /\ (s6Phase \in {"PUBLISHING_JOB", "NATIVE_PUBLISHING"} => s6Frame = curFrame)

Spec == Init /\ [][Next]_vars

=============================================================================
