---- MODULE Recovery ----
EXTENDS Naturals
CONSTANTS Stage, DropCheckpoint
VARIABLES phase, package, checkpoint, voice
vars == <<phase, package, checkpoint, voice>>
Init == /\ phase \in {"build", "capture"}
        /\ package = "old" /\ checkpoint = FALSE /\ voice = FALSE
\* firmwarefactory.build -> firmwarelocal.prepare_output, distinct input.
Prepare == /\ phase = "build" /\ phase' = "decode"
           /\ package' = (IF Stage THEN "old" ELSE "absent") /\ UNCHANGED <<checkpoint, voice>>
Ready == /\ phase = "decode" /\ phase' = "ready" /\ UNCHANGED <<package, checkpoint, voice>>
\* publish_output: same-filesystem replace is the commit point.
Publish == /\ phase = "ready" /\ phase' = "built"
           /\ package' = "new" /\ UNCHANGED <<checkpoint, voice>>
\* backup.run with optional voice enabled, fresh destination.
Save == /\ phase = "capture" /\ phase' = "archive"
        /\ checkpoint' = TRUE /\ UNCHANGED <<package, voice>>
Archive == /\ phase = "archive" /\ phase' = "complete"
           /\ voice' = TRUE /\ UNCHANGED <<package, checkpoint>>
Fail == /\ phase \in {"decode", "ready", "capture", "archive"}
        /\ phase' = CASE phase \in {"decode", "ready"} -> "buildFailed"
                      [] phase = "capture" -> "captureFailed"
                      [] OTHER -> "voiceFailed"
        /\ checkpoint' = (checkpoint /\ ~DropCheckpoint)
        /\ UNCHANGED <<package, voice>>
Done == /\ phase \in {"built", "complete", "buildFailed", "captureFailed", "voiceFailed"}
        /\ UNCHANGED vars
Next == Prepare \/ Ready \/ Publish \/ Save \/ Archive \/ Fail \/ Done
TypeOK == /\ phase \in {"build", "capture", "decode", "ready", "archive", "built", "complete", "buildFailed", "captureFailed", "voiceFailed"}
          /\ package \in {"old", "new", "absent"} /\ checkpoint \in BOOLEAN /\ voice \in BOOLEAN
PreservePackage == /\ (phase = "buildFailed" => package = "old")
                   /\ (phase = "built" => package = "new")
BackupOK == /\ (phase = "complete" => (checkpoint /\ voice))
            /\ (phase = "voiceFailed" => checkpoint)
            /\ (phase = "captureFailed" => ~checkpoint)
====
