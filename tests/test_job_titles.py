import base64

from branch_monkey_mcp.cerver_compute import job_titles as t


def cmd(prompt):
    b = base64.b64encode(prompt.encode()).decode()
    return f"set -e\nP=$(mktemp); S=$(mktemp); trap 'rm -f \"$P\" \"$S\"' EXIT\nbase64 -d > \"$P\" <<'CERVER_PROMPT_B64'\n{b}\nCERVER_PROMPT_B64\nclaude -p < \"$P\""


def test_prompt_inside_a_command_shows_the_request():
    c = cmd("Check for approved decisions that haven't been carried out. Then do them.")
    assert t.title(c) == "Check for approved decisions that haven't been carried out"
    assert t.kind(c) == "AI step"


def test_old_rows_have_only_the_first_words():
    c = " ".join(cmd("Check for approved decisions that haven't been carried out.").split())[:160]
    got = t.title(c, whole=False)
    assert got.startswith("Check for approved decisions that") and got.endswith("…")
    assert "B64" not in got


def test_the_session_name_wins():
    assert t.title(cmd("THE COMPANY: x"), "workflow: Email Outreach") == "Email Outreach"
    assert t.title(cmd("THE COMPANY: x"), "Bottleneck · Decide") == "Bottleneck · Decide"
    assert t.title("hi", "find-customers", shell=False) == "Find customers"


def test_names_that_say_nothing_are_skipped():
    for n in ("cerver session", "7aa6cf99-6067-4b2b-902c-8a4194fcabd2", "cd /tmp && ls", "", "workflow shell step", "step", "kompany-cron:5494586e-ecfa-4e26-949b-522269298415 · run"):
        assert t.title(cmd("Write 5 ads."), n) == "Write 5 ads"


def test_data_first_prompts_and_goals():
    assert t.title(cmd("THE COMPANY:\nTHE CONSTRAINT NOW (where")) == "AI step (no name given)"
    assert t.title(cmd('SITUATION:\n{\n "goal": "Email Outreach paused", "x": 1}')) == "Email Outreach paused"
    assert t.title(cmd("The previous step returned JSON in {")) == "Continue from the previous step"


def test_plain_commands_never_show_code():
    assert t.title("node scripts/daily-numbers-email.mjs") == "Run “daily numbers email”"
    assert t.title("cd /Users/x/Code && for d in */; do git -C $d log; done") == "Check recent code changes"
    assert t.title("df -h | grep disk") == "Run a command"


def test_a_message_to_an_agent_stays_as_written():
    assert t.title("how much disk is free?", shell=False) == "How much disk is free?"
    assert t.title("כמה מקום פנוי יש?", shell=False) == "כמה מקום פנוי יש?"


def test_broken_text_does_not_break_the_list():
    assert t.title("x <<'CERVER_PROMPT_B64' ////") == "AI step"
    assert t.title("", None) == "Run a command"


def test_paused_systems_and_quick_tests():
    assert t.title(cmd('SITUATION: {\n "goal": "Email Outreach paused at \\"send\\": approve?"}')) == "Email Outreach (paused)"
    assert t.title(cmd("Reply with exactly: OK")) == "Quick test"


def test_company_and_system_names_stay_whole():
    for n in ("TeamChess · Follow-up Nurture", "Original. · Daily Brief", "Kompany · Cody – Developer", "Open Office · Nes Ziona · Daily Brief"):
        assert t.title("ls", n) == n
    assert t.title("ls", "Email Follow-up") == "Email Follow-up"
