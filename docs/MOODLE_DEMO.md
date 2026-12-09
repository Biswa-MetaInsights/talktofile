# Moodle → TalktoFile demo

Status: code checks pass; private Moodle site registration, deployment of these
fixes, teacher/learner browser checks and recording are pending. No completed
Moodle integration or video is claimed by this document.

## Before recording

- Account owner creates the MoodleCloud trial with `metainsights.bv@gmail.com`,
  chooses their own password and verifies the account. Suggested site name:
  `talktofile-demo` if available. Use a private course and synthetic learners.
- Register the exact tool/platform values in `LTI_1_3.md`; keep grade/roster and
  Deep Linking services disabled. Deploy the reviewed backend and frontend fixes.
- Create a course named **Study skills — TalktoFile demo**, with an external-tool
  activity named **Ask your lesson with TalktoFile**. Add the fictional lesson
  below as a downloadable `.txt` resource.
- Verify teacher and learner launches authenticate without a second TalktoFile
  login, upload works, a grounded answer streams, token fragments disappear from
  the address bar and standalone sign-in works in a separate tab.
- Relaunch the same learner and verify the same internal account is reused. Sign
  out of the LMS tool and verify the normal TalktoFile authentication mode returns.
- Do not record signup, admin settings, personal inboxes, tokens or passwords.

## Sample lesson — fictional training material

Save only the following lesson as `active-recall-demo.txt` for upload:

```text
ACTIVE RECALL AND SPACED PRACTICE
Fictional sample lesson for the TalktoFile Moodle demo.

Active recall means trying to retrieve an idea from memory before checking the
source. After reading a short section, close it, write three points you remember,
then reopen the source and correct your answer. The checking step matters because
an unanswered or incorrect point identifies what needs another practice attempt.

Spaced practice means returning to the material over several sessions rather
than doing all practice at once. This sample class uses review sessions on days
1, 3 and 7. These intervals are an example classroom schedule, not a universal
scientific rule.

Twenty-minute practice plan:
1. Read one short section for five minutes.
2. Close it and answer three recall questions for five minutes.
3. Check and correct answers for five minutes.
4. Write two flashcards and plan the next review for five minutes.

Example flashcard:
Question: What must you do after trying to recall an answer?
Answer: Check it against the source and correct any missing or incorrect points.

This lesson does not compare the effects of sleep, nutrition or medication.
```

## Recording outline — about 90 seconds

| Time | Show | Caption / narration |
|---|---|---|
| 0–12 s | Moodle course, click the TalktoFile activity | “Open your study assistant directly from your Moodle course.” |
| 12–25 s | Real new-window launch, authenticated TalktoFile landing | “Moodle signs the learner into TalktoFile through LTI 1.3.” |
| 25–42 s | Upload the sample lesson | “For this pilot, upload an approved lesson file.” |
| 42–65 s | Ask: “Explain active recall in simple language. What should I do after recalling an answer?” | Show the real generated answer; check it against the lesson before keeping the take. |
| 65–82 s | Ask for three flashcards; show real output if successful | “Turn this lesson into practice questions.” |
| 82–90 s | Return to the course | “A focused pilot: one course, teacher feedback, then discuss a wider partnership.” |

Course files are **manually uploaded** in this pilot. LTI Core SSO does not
automatically import Moodle resources, restrict document answers by course, or
send grades back. Do not imply those features in captions. Keep failed attempts
out of the marketing cut, but resolve the underlying failure before recording
again. Do not create a simulated video that presents an untested launch as real.
