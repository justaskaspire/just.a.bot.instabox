# just.a.bot — AI Development Rules

## 1. Project Identity

This repository contains just.a.bot, a personal Telegram userbot built with Python and Pyrogram.

The project prioritizes:
- Stability and reliability.
- Lightweight execution.
- Modular architecture.
- Backward compatibility.
- Privacy and security.
- Compatibility with Bothosting.

All AI assistants must follow these rules when modifying this repository.

## 2. Golden Rule: Protect Existing Functionality

- NEVER delete existing commands, handlers, plugins, or features unless explicitly requested.
- NEVER rename existing commands without permission.
- NEVER replace working implementations with simplified alternatives without approval.
- NEVER rewrite entire files when a targeted modification is sufficient.
- Preserve existing command syntax and behavior.
- Preserve existing user settings and configuration.
- Do not remove functionality simply because it appears unnecessary.

Existing working functionality takes priority over new features.

## 3. Modular Architecture

- Place new commands and features inside separate modules in `plugins/`.
- Keep `main.py` lightweight.
- Avoid putting large implementations inside existing plugin files.
- Reuse existing utilities whenever possible.
- Follow the repository's existing architecture and coding conventions.
- Ensure new plugins are correctly imported and registered.
- Never create duplicate command handlers.

## 4. Error Handling

- Isolate errors within individual commands.
- Handle expected API, network, and filesystem failures.
- Prevent one failed command from affecting unrelated commands.
- Provide understandable error messages.
- Log useful debugging information without exposing secrets.
- Avoid silently swallowing exceptions.
- Do not use broad exception handling as a substitute for proper error handling.

## 5. Dependency Management

- Keep requirements.txt minimal.
- Avoid heavyweight libraries.
- Check whether existing libraries can perform the required task.
- Never install unnecessary machine-learning frameworks.
- Check Python version compatibility before adding packages.
- Update requirements.txt whenever a new dependency is introduced.
- Never remove existing dependencies without verifying they are unused.

## 6. Hosting Compatibility

The bot runs on Bothosting with limited resources.

Target environment:
- RAM: 256 MB.
- CPU: Limited shared allocation.
- Storage: 512 MB.

Therefore:
- Avoid unnecessary background processes.
- Avoid memory-intensive operations.
- Avoid loading large models.
- Avoid unnecessary threads and subprocesses.
- Clean temporary files after completed or failed jobs.
- Prevent memory leaks.
- Use streaming where practical.
- Avoid downloading entire files into memory unnecessarily.

Never assume unlimited CPU, RAM, or storage.

## 7. Queue and Job Management

- Preserve existing queue functionality.
- Jobs must execute sequentially when the queue is configured for sequential execution.
- Never allow one failed job to permanently block the queue.
- Handle cancellation safely.
- Prevent duplicate job execution.
- Clean temporary files after job completion or cancellation.
- Keep job status accurate.
- Never silently discard queued jobs.

Do not modify queue behavior without explicit permission.

## 8. Media Processing

- Preserve existing FFmpeg functionality.
- Avoid unnecessary encoding passes.
- Check available disk space before large operations.
- Handle FFmpeg failures properly.
- Clean temporary input and output files.
- Prevent incomplete files from being presented as successful results.
- Avoid unnecessary quality degradation.
- Respect user-selected compression settings.

## 9. Security and Privacy

- Never expose Telegram session strings.
- Never expose API hashes, API IDs combined with secrets, tokens, or passwords.
- Never hardcode credentials.
- Never upload private credentials to GitHub.
- Never collect or retain unnecessary user data.
- Do not introduce unnecessary tracking or analytics.
- Keep sensitive information out of logs and error messages.

## 10. GitHub and Version Control

- Never delete commits without explicit permission.
- Never force-push without explicit permission.
- Never revert a working commit without explaining the consequences.
- Never overwrite unrelated user changes.
- Prefer small, focused commits.
- Inspect the current branch and recent commits before modifying code.
- Preserve the existing Git history.

## 11. Testing Requirements

Before declaring a modification complete:

1. Inspect the existing implementation.
2. Understand dependencies and related handlers.
3. Identify possible side effects.
4. Make the smallest necessary changes.
5. Check Python syntax.
6. Check imports and plugin registration.
7. Test affected functionality where possible.
8. Check that unrelated commands remain untouched.
9. Review the final Git diff.

Never claim something was tested if it was not.

If testing is impossible, clearly explain what remains unverified.

## 12. Deployment Protection

- Never modify hosting settings without permission.
- Never change startup commands unnecessarily.
- Preserve the existing deployment configuration.
- Check compatibility with Bothosting before introducing changes.
- Do not assume a successful GitHub push means deployment succeeded.
- Distinguish between successful deployment and successful runtime operation.

## 13. Change Reporting

After every modification, provide:

- Files created.
- Files modified.
- Files deleted, if any.
- Commands added or changed.
- Dependencies added or removed.
- Tests performed.
- Known limitations.
- Deployment instructions, if necessary.

Always disclose destructive or potentially breaking changes before performing them.

## 14. Development Philosophy

Stability over complexity.

Small changes over complete rewrites.

Existing functionality over unnecessary replacements.

Low resource consumption over heavyweight solutions.

Verified results over assumptions.

Never sacrifice a working bot to introduce an experimental feature.

## FINAL RULE

If a requested modification could break existing functionality, stop and explain the risk before proceeding.

When uncertain, inspect first. Never guess, never silently remove functionality, and never pretend an untested modification works.
