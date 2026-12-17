# Design history

Design specs and step-by-step implementation plans written while building
FIMeval GUI (May–Aug 2026). They were kept locally until the original
developer left in Dec 2026 and are saved here so the reasoning isn't lost.

**These are history, not documentation.** Each file describes the app as it
was planned on its date; later work changed a lot (for example, the handoff
spec from 2026-07-01 assumed FIMbench and FIMeval share one portal and one
MinIO, which turned out to be false — see §3 of the Developer's Guide for
what was built). Trust the code and [`../DEVELOPER_GUIDE.md`](../DEVELOPER_GUIDE.md)
where they disagree.

- `specs/` — the design for a feature (what and why).
- `plans/` — the task-by-task implementation plan that followed it.

File names start with the date written.
- `pages/` — two standalone HTML pages: the script for the 2026-11-05 weekly
  demo, and the manual test guide used for the upload guards (BE49 and
  FE42/FE43). Open them in a browser.

A PDF of [`../specs/performance-story.md`](../specs/performance-story.md) is
at [`../specs/performance-story.pdf`](../specs/performance-story.pdf).
