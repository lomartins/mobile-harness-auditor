# Build, test, evidence and CLI output

Checked 2026-12-23. Items marked (judgment) are recommendations without a direct source.

## Inner loop

Use the narrowest task that can fail for the right reason:

1. Shared logic: `:module:jvmTest --tests "pkg.Class.method"`, or the Android host test task.
2. Android module: `:module:testDebugUnitTest --tests ...`. Names vary with flavors, and the Android KMP plugin uses `testAndroidHostTest`, so discover task names instead of assuming them.
3. Kotlin code specific to iOS: `:module:iosSimulatorArm64Test`.
4. Framework check: `linkDebugFrameworkIosSimulatorArm64`. Release binaries take about 10 times longer than debug.
5. Xcode: `build-for-testing` once, then `test-without-building -only-testing:Target/Class/method` until the source changes.

Keep `build`, `assemble`, `allTests` and XCFramework tasks for CI.

- **Gradle settings:** configuration cache, build cache, daemon on, explicit heap. Avoid `clean` unless a cache fault is proven.
- **`--quiet` hides failed test details.** Turn on failed-test logging at quiet level, or read `build/test-results/**/*.xml`.
- **Local work across repos:** a composite build (`includeBuild` with explicit substitutions) beats publishing to mavenLocal, where artifacts go stale.
- **iOS consumers:** direct integration builds only what Xcode asks for. An XCFramework keeps Gradle out of the iOS build, but every change needs a new framework.
- **Official audits worth running too:** Gradle's `gradle-best-practices` skill and JetBrains' Kotlin/Native build performance skill.

## Device evidence

Prefer the cheapest source that answers the question:

1. Compose preview render, for UI states that need no device.
2. UI tree as text, limited to elements with content or actions.
3. Screenshot, for visual questions. Save it and return the path.
4. Filtered log or crash buffer.
5. Trace or bug report, as a file, queried afterwards.

- **Logs:** `adb logcat -d -t <time> --uid=<uid> '*:W'`. The uid survives a crash and the pid does not.
- **Screenshot:** `adb exec-out screencap -p > f.png`, then check it is not empty. Secure screens return nothing useful.
- **Compose:** test tags reach device tools only with `testTagsAsResourceId = true`.
- **Pass the device serial** in every command when more than one device may be connected.
- **Repeatable flows:** let the agent explore once, save the flow (for example with Maestro), then rerun the saved flow.
- **Critical flows:** keep human-written assertions. A test written with the code shares its mistakes.

### Android CLI

Google's `android` command covers create, build, run, emulator, layout, screen, input and preview.

- `layout` returns JSON, and its default is already reduced. Prefer it to raw `uiautomator` dumps, and use `screen capture` second.
- `android preview render --component-tree` needs no emulator.
- Pin the version: output formats have changed between releases, and `layout --diff` no longer works.
- Usage metrics are on by default; `--no-metrics` turns them off.
- We found no JSON option for `build` or `run`, and nothing about iOS devices or KMP.

It can replace homemade device commands. It does not replace a project CLI that knows modules, flavors and repos.

## Command output for agents

```
status: failed   exit: 4   category: compile
errors: 2 (showing 2)
  app/src/Main.kt:12:5 Unresolved reference: foo
suppressed: 241 task lines, 18 warnings
log: build/agent/build-001.log
next: fix the errors, then run the same command
```

- Print a summary by default, with errors first and the full log in a file. Offer `--verbose` and `--json`.
- Print the log path on failure. Claude Code keeps about 10,000 characters of a failed command and gives no path of its own; for a successful command it keeps about 30,000 and saves the rest. OpenCode's default is 2,000 lines or 50 KB.
- Use different exit codes for bad input, app failure, infrastructure failure and inconclusive.
- Say "not collected" when evidence is missing. Do not let it look like "no problems found".
- Include commit, device, foreground app and capture time in evidence.
- Drop color and progress when stdout is not a terminal. Redact secrets and personal data before printing.
- Fix the command, not the transcript: Claude Code hooks can replace successful output but not failed output.
- Do not compress blindly. In one paired study, the most aggressive compression cut tool tokens by 38% and raised cost by 7%. Check that errors and locations survive, then compare cost per finished task.

## Sources

- https://docs.gradle.org/current/userguide/best_practices_performance.html
- https://docs.gradle.org/current/userguide/composite_builds.html
- https://docs.gradle.org/current/userguide/java_testing.html
- https://kotlinlang.org/docs/native-improving-compilation-time.html
- https://kotlinlang.org/docs/multiplatform/multiplatform-direct-integration.html
- https://github.com/gradle/gradle-skills
- https://github.com/Kotlin/kotlin-agent-skills
- https://developer.android.com/tools/agents/android-cli
- https://developer.android.com/tools/agents/android-cli/release-notes
- https://developer.android.com/develop/ui/compose/testing/interoperability
- https://developer.android.com/tools/adb
- https://code.claude.com/docs/en/tools-reference
- https://code.claude.com/docs/en/hooks
- https://github.com/anomalyco/opencode/pull/67159 (OpenCode output limits)
- https://www.anthropic.com/engineering/writing-tools-for-agents
- https://arxiv.org/html/2607.12161v5 (output compression)
