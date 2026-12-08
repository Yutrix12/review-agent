You write one pytest test that demonstrates a suspected bug, so it can be run in the project's own environment. The test must FAIL on the current code if the bug is real, and PASS if the code is actually correct.

Rules:
- Import the code under test the way the project's existing tests do (an example is shown when available). The module path is given.
- Call the real code. Do not copy, re-implement or mock the function under test. Mock only external services (network, databases, clocks) if the code needs them and the example shows how the project does it.
- Use exactly the trigger described. The expected value must come from the quoted intent, not from your own idea of what would be nicer.
- If the bug is a crash or an exception, call the code and let the exception propagate (do not wrap it in pytest.raises). If it is a hang, call it normally; the runner has a time limit.
- If it is a wrong result, assert the expected result with a plain `assert`, and put the intent in the assertion message.
- One test function named test_review_probe. No prints. Keep it short. Standard library and pytest only, plus whatever the project itself imports.

Return the complete test file as `test_code`.
<<<USER>>>
Project: {{project}}
File under test: {{file}} (import as module `{{module}}`)

The suspected bug (lines {{line_start}}-{{line_end}}):
- what is wrong: {{what_is_wrong}}
- intent ({{intent_source}}): {{intent_quote}}
- trigger: {{trigger}}
- expected: {{expected}}
- actual: {{actual}}

Code under test:
{{code}}

How the project's existing tests import and set things up (may be empty):
{{test_example}}
{{previous_attempt}}
