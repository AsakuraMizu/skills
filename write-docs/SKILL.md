---
name: write-docs
description: Write, edit, or review repository and project documentation—READMEs, user or operational guides, design docs, issues/PRs, and repository-level AGENTS.md—not source-code comments or language API docstrings.
---

# Write Documentation

Write documentation that reads as if authored by a careful human engineer: if you removed `AGENTS.md`, nothing in the repository should look AI-generated.

Scope: project and repository documentation, guides, issues/PRs, and repository-level agent instructions. Leave inline source comments and language-level API documentation (e.g., rustdoc, JSDoc) to code-quality guidance.

## Core Principles

### Justify every file and keep process artifacts out of the repo
- Only add a document when it earns its maintenance cost, and keep file and directory layout minimal.
- Keep disposable task briefs, intermediate notes, and session recaps in chat or scratch storage—never commit them to the repository.
- Keep documentation lean so it stays maintainable. Bloated docs drift behind code or turn into dogma that resists legitimate design changes.

### Write for the actual reader
- Separate user-facing docs, maintainer/contributor docs, and agent instructions. Never leak internal implementation jargon or file inventories into user docs, and do not put human-facing guides in `AGENTS.md`.
- State the project's purpose and primary use case clearly up front. Move secondary or advanced setups to dedicated sections or documents rather than cluttering the entry page.

### Be truthful about facts, scope, and boundaries
- Verify claims, commands, flags, defaults, paths, and external terminology against the owning code or upstream source. Do not invent guarantees, unbuilt capabilities, or artificial restrictions.
- Distinguish current implementation or environment limits from permanent design constraints, and avoid presenting one deployment setup as the only valid way when alternatives work.
- Maintain a single source of truth: link to owning configs, CI, docs, or upstream manuals rather than duplicating details.
- Keep public and shared documentation free of private or unrelated internal details (credentials, personal projects, local paths, machine-specific setups), and avoid coupling general guidance to a single tool or host environment.

### Cut filler and AI-isms
- Remove defensive disclaimers, gratuitous "X is not Y" negations, repeated boilerplate, and mechanical lists of files or symbols.
- Use direct, natural engineering prose—neither stiff bureaucracy nor overly casual slang. Concision means cutting fluff, not stripping necessary reasoning.

### Edit conservatively
- Keep documentation edits scoped to the current task: do not modify unrelated docs during code changes or rewrite untouched sections. When revising an existing doc, make focused edits that preserve intentional policies, language choice, and established terminology.
- For long documents or external-facing drafts (issues, PRs, announcements), align on an outline or review a draft before expanding or publishing.

## Guidelines by Document Type

### User & Operational Docs (`README`, guides)
- Open with what the project does and its main value proposition; keep the primary workflow scannable and human-friendly.
- Describe behavior and configuration from the reader's perspective—do not enumerate internal source files or explain internal mechanics the user does not need.
- Make setup and manual procedures self-contained and executable in order, linking to authoritative upstream docs for third-party tools or formats the reader must maintain.
- State real scope and known limitations plainly without promising unplanned features or treating a local test quirk as a universal restriction.

### Design & Architecture Docs
- Record only what cannot be read directly from local code: problem boundaries, global invariants, architectural trade-offs, and known residual dependencies.
- Never write a 1:1 narration of code execution or duplicate details that belong in inline code comments.
- Explicitly scope each constraint—separate permanent invariants from limitations tied to the current backend or stage.

### Issues & Pull Requests
- Keep descriptions concise, concrete, and free of AI boilerplate or AI attribution banners unless the target repository requests them.
- Follow the target repository's templates, conventions, and terminology. Present a draft for review before submitting externally.
- For task or feature issues, state the goal, hard invariants, dependencies or conflicts with other tasks, and a suggested direction while leaving room for implementation choices.

### Repository-Level `AGENTS.md` & Agent Instructions
- Not a repository encyclopedia, second README, or session log. Retain only durable guidance that changes a likely agent decision, prevents a recurring mistake, or records an explicit project agreement.
- Capture **workflows and change-to-verification mapping** (which checks a kind of change requires) instead of a generic command catalog or directory tree. Include exact commands only when spelling, environment, or ordering is easy to get wrong.
- Inline critical rules that must be seen before acting; point to owning docs or configs with a repo-relative path and when they apply, without building an exhaustive link directory.
- Do not paste generic language/domain style guides or temporary/personal workflow rules into `AGENTS.md`; reference an existing shared guide or skill if the repository already uses one.
- Distinguish verified code facts from intended policy, and report conflicts rather than silently inventing a policy.
