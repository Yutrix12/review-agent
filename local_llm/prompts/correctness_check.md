A test was written to demonstrate a suspected bug, and it failed when run against the real code. Before this is reported as a reproduced bug, decide whether the failure shows that the CODE is wrong, or only that the TEST is wrong.

The test is wrong (not a bug) if any of these hold:
- its expected value or expected behaviour does not follow from the intent: the quote given, or anything the code itself states (shown under "Intent stated in the code": docstrings, comments, signatures, names). It is wrong if it assumes something none of these say. A function or parameter name counts as intent when its plain meaning is unambiguous: a function named `sort...` must return its input in order, `is_empty` must say whether something is empty. A crash, exception or hang on a valid input needs no more intent than that;
- it calls the code in a way the code was never meant to be called (wrong arguments, a broken precondition, a missing setup step that the project's own tests do);
- it fails for a reason unrelated to the claimed bug (an import problem, a typo in the test, a different error than the one claimed).
- it only shows that the code is slow: the claimed bug is about efficiency, memory or complexity, or the test fails only by timing out or hitting the recursion limit on a deliberately huge input. That is a performance issue, not a correctness bug. (A test that hangs on a normal-sized input, where the claim is that the code never terminates, is a correctness bug.)

Fill in, in this order:
1. failure_reason: in one sentence, why the test failed, according to the output.
2. supporting_intent: copy, word for word, the line of the quoted intent or of the intent stated in the code that says what should happen here (for a name, copy the name; for a crash or hang, write "universal"). Leave it empty if nothing says it.
3. intended_result: what that intent says the result should be for the test's input, worked out yourself without looking at what the test expected.
4. expectation_supported: yes if the test expected the intended result (or, for a crash or hang, only that the call completes); no otherwise.
5. verdict: code_bug if the failure shows the code violating that intent on a valid input; test_problem otherwise.
<<<USER>>>
Claimed bug: {{what_is_wrong}}
Intent quoted by the reviewer ({{intent_source}}): {{intent_quote}}

Intent stated in the code:
{{intent_in_code}}

Trigger: {{trigger}}

Test:
{{test_code}}

Test output (end):
{{test_output}}
