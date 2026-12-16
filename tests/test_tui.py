import importlib.util
import io
import threading
import time
import unittest
from dataclasses import replace
from unittest import mock

from mutant_strain import NAME
from mutant_strain.coverage import LineCoverage
from mutant_strain.live_state import Tally, execution_summary
from mutant_strain.mutators import Mutant
from mutant_strain.report import hint
from mutant_strain.results import CombinedResult, MutantResult, MutantState, SurvivorKind

HAS_TEXTUAL = importlib.util.find_spec("textual") is not None
if HAS_TEXTUAL:
    # Rich is what Textual draws with, so it is installed when Textual is, and only then.
    from rich.console import Console as RichConsole
    from rich.console import Group
    from rich.table import Table
    from rich.text import Text
    from textual.widgets import DataTable, Static, TabbedContent

    from mutant_strain.safety_nets import Level, RelaxedSafetyNet, SafetyNet
    from mutant_strain.tui import (
        EQUIVALENT_HINT,
        WORKER_POLL_SECONDS,
        CodeView,
        LiveApp,
        MutationMap,
        RunHeader,
        TuiConsole,
        change,
        diff_view,
        header_row,
        mutant_details,
        run_position,
        state_text,
        whole_change,
    )

SOURCE = "int clamp(int a, int b)\n{\n    if (a < b)\n        return a;\n    return b;\n}\n"
MUTANT = Mutant("src/clamp.cpp", 3, 11, SOURCE.index("<"), "ror", "<", "<=")
SECOND_MUTANT = Mutant("src/clamp.cpp", 3, 11, SOURCE.index("<"), "ror", "<", ">=")
LINE_COVERAGE = LineCoverage(count=12, branches=2, branches_taken=2)
SIZE = (120, 36)


def survived(mutant: Mutant, test: str = "sample_tests") -> MutantResult:
    return MutantResult(mutant, test, MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, "clamp(int, int)")


def killed(mutant: Mutant, test: str = "other_tests") -> MutantResult:
    return MutantResult(mutant, test, MutantState.KILLED, None, "clamp(int, int)")


ASAN_OFF = "fails in 2 translation unit(s), e.g. src/clamp.cpp"


def text_of(renderable: object, width: int = 120) -> str:
    out = io.StringIO()
    RichConsole(width=width, file=out, color_system=None).print(renderable)
    return out.getvalue()


def make_console() -> "TuiConsole":
    return TuiConsole(io.StringIO(), io.StringIO(), headless=True)


def run_two_mutants(console: "TuiConsole") -> None:
    """The console hooks a per-test run makes for one killed and one surviving mutant."""
    console.stage_started("Test 1/2: sample_tests")
    console.plan([MUTANT, SECOND_MUTANT])
    console.mutant_started(0, SOURCE, MUTANT)
    console.mutant_evaluated(killed(MUTANT, "sample_tests"), SOURCE, LINE_COVERAGE)
    console.mutant_finished(0, MutantState.KILLED)
    console.mutant_started(1, SOURCE, SECOND_MUTANT)
    console.mutant_evaluated(survived(SECOND_MUTANT), SOURCE, LINE_COVERAGE)
    console.mutant_finished(1, MutantState.SURVIVED)


@unittest.skipUnless(HAS_TEXTUAL, "the TUI needs Textual")
class DiffViewTest(unittest.TestCase):
    def test_shows_the_original_and_mutated_line_in_context(self) -> None:
        self.assertEqual(
            text_of(diff_view(SOURCE, MUTANT, context=1)).splitlines(),
            ["  2 │ {", "- 3 │     if (a < b)", "+ 3 │     if (a <= b)", "  4 │         return a;"],
        )

    def test_context_is_clipped_at_the_file_edges(self) -> None:
        first = Mutant("f.cpp", 1, 1, 0, "aor", "+", "-")
        self.assertEqual(
            text_of(diff_view("+x\ny\n", first, context=2)).splitlines(), ["- 1 │ +x", "+ 1 │ -x", "  2 │ y"]
        )


@unittest.skipUnless(HAS_TEXTUAL, "the TUI needs Textual")
class ChangeCellTest(unittest.TestCase):
    def cell(self, operator: str, original: str, replacement: str) -> str:
        return change(Mutant("src/clamp.cpp", 3, 5, 40, operator, original, replacement)).plain

    def test_an_operator_is_shown_with_its_replacement(self) -> None:
        self.assertEqual(change(MUTANT).plain, "< → <=")

    def test_what_replaces_a_statement_is_green_as_the_replacement_of_an_operator_is(self) -> None:
        self.assertEqual(change(Mutant("src/clamp.cpp", 3, 5, 40, "sdl", "g();", "if (false) { g(); }")).style, "green")

    def test_a_statement_is_shown_by_what_becomes_of_it_in_no_more_room_than_an_operator_takes(self) -> None:
        for (operator, original, replacement), shown in {
            ("sdl", "count(item);", "if (false) { count(item); }"): "skipped",
            ("sdl", "{", "{ return;"): "return;",
            ("rvr", "first + second * third", "!(first + second * third)"): "!(…)",
            ("rvr", "count", "(count) == 0"): "… == 0",
            ("rvr", "node", "((void)(node), nullptr)"): "nullptr",
            ("rvr", "node", "((void)(node), (void *)0)"): "NULL",
            ("rvr", "true", "false"): "false",
        }.items():
            with self.subTest(replacement=replacement):
                self.assertEqual(self.cell(operator, original, replacement), shown)
                self.assertLessEqual(len(shown), len(self.cell("lcr", "&&", "||")))


@unittest.skipUnless(HAS_TEXTUAL, "the TUI needs Textual")
class MutantDetailsTest(unittest.TestCase):
    """The details of the mutant that a table selects: a row for each fact, with its label at the left."""

    def setUp(self) -> None:
        self.console = make_console()
        run_two_mutants(self.console)
        self.state = self.console.live_state
        self.state.durations = {SECOND_MUTANT.id: 1.234}
        tests = ("sample_tests", "other_tests")
        self.survivor = CombinedResult(
            SECOND_MUTANT, MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, "clamp(int, int)", (), tests
        )
        self.killed = CombinedResult(MUTANT, MutantState.KILLED, None, None, tests, tests)

    def facts(self, entry: CombinedResult) -> "Table":
        """The table of facts of the details of `entry`, after checking that a blank line comes before the source."""
        details = mutant_details(self.state, entry)
        assert isinstance(details, Group)
        facts, blank, _ = details.renderables
        assert isinstance(facts, Table) and isinstance(blank, Text)
        self.assertEqual(blank.plain, "")
        return facts

    def rows(self, entry: CombinedResult) -> "dict[str, Text]":
        """The rows of the details of `entry`, by label."""
        facts = self.facts(entry)
        labels = [label.plain.strip() for label in facts.columns[0].cells if isinstance(label, Text)]
        values = [Text(value) if isinstance(value, str) else value for value in facts.columns[1].cells]
        return {label: value for label, value in zip(labels, values, strict=True) if isinstance(value, Text)}

    def test_a_survivor_shows_its_id_with_how_to_ignore_it_and_what_it_survived(self) -> None:
        rows = self.rows(self.survivor)

        self.assertEqual(list(rows), ["id", "state", "operator", "function", "coverage", "survived", "hint", "time"])
        identity = rows["id"]
        self.assertEqual(
            [(identity.plain[span.start : span.end], span.style) for span in identity.spans],
            [(SECOND_MUTANT.id, "bold"), ("  " + EQUIVALENT_HINT, "dim")],
        )
        self.assertEqual(rows["state"].plain, state_text(MutantState.SURVIVED).plain)
        self.assertEqual(rows["operator"].plain, "ror  < → >=")
        self.assertEqual(rows["function"].plain, "clamp(int, int)")
        executions = self.state.contexts[SECOND_MUTANT.id].executions
        self.assertEqual(rows["coverage"].plain, execution_summary(3, executions))
        self.assertEqual(rows["survived"].plain, "not_detected under sample_tests, other_tests")
        self.assertEqual((rows["hint"].plain, rows["hint"].style), (hint(self.survivor), "yellow"))
        self.assertEqual(rows["time"].plain, "1.23s")

    def test_a_survivor_of_no_kind_shows_only_the_tests_it_survived(self) -> None:
        rows = self.rows(replace(self.survivor, survivor=None))

        self.assertEqual(rows["survived"].plain, "under sample_tests, other_tests")

    def test_a_killed_mutant_shows_its_id_alone_and_the_tests_that_killed_it(self) -> None:
        rows = self.rows(self.killed)

        self.assertEqual(list(rows), ["id", "state", "operator", "function", "coverage", "killed by"])
        self.assertEqual(rows["id"].plain, MUTANT.id)
        self.assertEqual(rows["function"].plain, "unknown")
        self.assertEqual(rows["killed by"].plain, "sample_tests, other_tests")

    def test_a_survivor_warns_of_the_safety_nets_off_without_which_it_may_survive(self) -> None:
        nets = [
            RelaxedSafetyNet(SafetyNet.ASAN, Level.IGNORE, ASAN_OFF),
            RelaxedSafetyNet(SafetyNet.UBSAN, Level.IGNORE, ASAN_OFF),
        ]
        self.console.safety_nets_checked(nets, [])

        caution = self.rows(self.survivor)["caution"]

        expected = "asan, ubsan off: this mutant may survive only because of that; 4 Stats explains"
        self.assertEqual((caution.plain, caution.style), (expected, "bold red"))
        self.assertNotIn("caution", self.rows(self.killed))

    def test_each_fact_takes_one_line(self) -> None:
        facts = self.facts(self.survivor)

        self.assertEqual(len(text_of(facts).splitlines()), len(facts.rows))

    def test_a_label_stays_on_one_line_in_a_narrow_panel(self) -> None:
        self.assertIn("killed by", text_of(self.facts(self.killed), width=14))

    def test_the_whole_change_shows_the_original_in_red_and_its_replacement_in_green(self) -> None:
        shown = whole_change(SECOND_MUTANT)

        self.assertEqual(
            [(shown.plain[span.start : span.end], span.style) for span in shown.spans], [("<", "red"), (">=", "green")]
        )


@unittest.skipUnless(HAS_TEXTUAL, "the TUI needs Textual")
class HeaderRowTest(unittest.TestCase):
    def row(self, left: str, right: str, width: int) -> str:
        return text_of(header_row(Text(left), Text(right)), width)

    def test_the_right_side_ends_at_the_edge_without_the_blank_it_ends_with(self) -> None:
        self.assertEqual(self.row("left", "right ", 12), "left   right\n")

    def test_the_left_side_is_cut_with_an_ellipsis_to_the_room_the_right_side_leaves(self) -> None:
        self.assertEqual(self.row("a long title", "right ", 12), "a lon… right\n")

    def test_a_right_side_wider_than_the_row_is_cut_and_not_wrapped(self) -> None:
        # The header is two lines high: a row that wraps would push the other one out of sight.
        self.assertEqual(self.row("left", "two words", 6), "…two …\n")


@unittest.skipUnless(HAS_TEXTUAL, "the TUI needs Textual")
class RunHeaderTest(unittest.TestCase):
    """The first row of the header, drawn without an app."""

    def setUp(self) -> None:
        self.console = make_console()
        self.console.stage_started("all tests")
        self.header = RunHeader()

    def first_row(self, width: int, paused: bool = False) -> str:
        return text_of(self.header.render_state(self.console.live_state, paused), width).splitlines()[0]

    def test_the_position_is_the_name_of_the_tool_on_a_badge_and_then_the_stage_in_bold(self) -> None:
        position = run_position(self.console.live_state)
        self.assertEqual(position.plain, f" ◆ {NAME}   all tests")
        self.assertEqual(
            [(position.plain[span.start : span.end], span.style) for span in position.spans],
            [(f" ◆ {NAME} ", "bold black on dark_cyan"), ("all tests", "bold")],
        )

    def test_a_row_as_wide_as_the_position_and_the_state_of_the_run_shows_both_whole(self) -> None:
        self.console.run_finished()
        row = f" ◆ {NAME}   all tests ✔ finished"
        self.assertEqual(self.first_row(len(row)), row)

    def test_the_safety_net_badge_stands_before_the_state_of_the_run_with_a_blank_between_them(self) -> None:
        self.console.safety_nets_checked([RelaxedSafetyNet(SafetyNet.ASAN, Level.IGNORE, ASAN_OFF)], [])
        self.console.run_finished()
        # Each badge has a blank on either side of its text, which makes three with the one between them.
        self.assertRegex(self.first_row(80), r"all tests +! 1 safety net off   ✔ finished$")

    def test_a_paused_run_says_so_in_place_of_what_it_is_doing(self) -> None:
        self.assertRegex(self.first_row(80, paused=True), r"‖ pausing after this mutant$")
        self.assertRegex(self.first_row(80, paused=False), r" preparing$")

    def test_no_column_takes_a_click_before_the_first_row_is_drawn(self) -> None:
        self.assertEqual(self.header.safety_columns, range(0))


@unittest.skipUnless(HAS_TEXTUAL, "the TUI needs Textual")
class LiveAppTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.console = make_console()
        self.app = LiveApp(self.console)

    async def settle(self, pilot: object) -> None:
        self.app.refresh_from_state()
        await pilot.pause()  # type: ignore[attr-defined]

    async def test_run_view_shows_the_test_the_queue_and_the_running_mutant(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            self.console.stage_started("Test 1/2: sample_tests")
            self.console.plan([MUTANT, SECOND_MUTANT])
            self.console.mutant_started(0, SOURCE, MUTANT)
            self.console.status("[1/2] src/clamp.cpp:3:11 [ror] `<` → `<=`  building…")
            self.console.build_started("cmake --build build")
            self.console.build_output("[1/2] Building CXX object clamp.cpp.o")
            await self.settle(pilot)
            header = text_of(self.app.query_one(RunHeader).content)
            self.assertIn("Test 1/2: sample_tests", header)
            self.assertIn("mutant 1/2", header)
            self.assertIn("building", header)
            queue = self.app.query_one("#queue", DataTable)
            self.assertEqual(queue.row_count, 2)
            self.assertIn("running", text_of(queue.get_row_at(0)[0]))
            self.assertIn("pending", text_of(queue.get_row_at(1)[0]))
            self.assertIn("+ 3 │     if (a <= b)", text_of(self.app.query_one(CodeView).content))

    async def test_header_totals_count_each_mutant_once(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            run_two_mutants(self.console)
            self.console.mutant_evaluated(survived(MUTANT, "other_tests"), SOURCE, LINE_COVERAGE)
            await self.settle(pilot)
            header = text_of(self.app.query_one(RunHeader).content)
            self.assertIn("score 50.0%", header)
            self.assertIn("killed 1", header)
            self.assertIn("survived 1", header)

    async def test_survivors_view_shows_the_selected_survivor_with_its_context(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            run_two_mutants(self.console)
            await self.settle(pilot)
            await pilot.press("2")
            await pilot.pause()
            self.assertEqual(self.app.query_one(TabbedContent).active, "survivors")
            self.assertEqual(self.app.query_one("#survivor-table", DataTable).row_count, 1)
            detail = text_of(self.app.query_one("#survivor-detail", Static).content)
            self.assertIn(f"id         {SECOND_MUTANT.id}", detail)
            self.assertIn("function   clamp(int, int)", detail)
            self.assertIn("line 3 executed 12 times by sample_tests; 2/2 branches taken", detail)
            self.assertIn("survived   not_detected under sample_tests", detail)
            self.assertIn("add a test where `<` and `>=` give different results", detail)
            self.assertIn("+ 3 │     if (a >= b)", detail)

    async def test_tabs_switch_with_numbers_tab_and_the_mouse(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            tabs = self.app.query_one(TabbedContent)
            await pilot.press("4")
            await pilot.pause()
            self.assertEqual(tabs.active, "stats")
            await pilot.press("tab")
            await pilot.pause()
            self.assertEqual(tabs.active, "log")
            await pilot.press("shift+tab")
            await pilot.pause()
            await pilot.press("shift+tab")
            await pilot.pause()
            self.assertEqual(tabs.active, "mutants")
            await pilot.click("#--content-tab-run")
            await pilot.pause()
            self.assertEqual(tabs.active, "run")

    async def test_switching_views_moves_focus_into_the_new_view(self) -> None:
        """Focus left in a hidden view would move to a neighbour there, which switches back to that view."""
        async with self.app.run_test(size=SIZE) as pilot:
            tabs = self.app.query_one(TabbedContent)
            self.assertIs(self.app.focused, self.app.query_one("#queue"))
            for key, view, widget in (
                ("5", "log", "#transcript"),
                ("4", "stats", "#stats-files"),
                ("tab", "log", "#transcript"),
                ("1", "run", "#queue"),
            ):
                await pilot.press(key)
                await pilot.pause()
                self.assertEqual(tabs.active, view, key)
                self.assertIs(self.app.focused, self.app.query_one(widget), key)

    async def test_a_late_activation_for_a_view_already_left_is_ignored(self) -> None:
        """A view's activation message can arrive after the user has moved on, as when tab follows 4 quickly.

        Focusing into that view would switch back to it.
        """
        async with self.app.run_test(size=SIZE) as pilot:
            tabs = self.app.query_one(TabbedContent)
            await pilot.press("5")
            await pilot.pause()
            # get_tab is annotated as returning a Tab, though in a TabbedContent it is the ContentTab the message wants.
            tabs.post_message(TabbedContent.TabActivated(tabs, tabs.get_tab("stats")))  # type: ignore[arg-type]
            await pilot.pause()
            self.assertEqual(tabs.active, "log")
            self.assertIs(self.app.focused, self.app.query_one("#transcript"))

    async def test_mutants_view_filters_by_state(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            run_two_mutants(self.console)
            await self.settle(pilot)
            await pilot.press("3")
            await pilot.pause()
            table = self.app.query_one("#mutant-table", DataTable)
            self.assertEqual(table.row_count, 2)
            await pilot.click("#filter-survived")
            await pilot.pause()
            self.assertEqual(table.row_count, 1)
            self.assertIn(SECOND_MUTANT.id, text_of(self.app.query_one("#mutant-detail", Static).content))
            await pilot.press("f")
            await pilot.pause()
            self.assertEqual(self.app.state_filter, None)

    async def test_selecting_a_queue_entry_opens_it_in_the_mutant_browser(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            run_two_mutants(self.console)
            await self.settle(pilot)
            await pilot.press("up")
            await pilot.pause()
            self.assertFalse(self.app.following)
            await pilot.press("enter")
            await pilot.pause()
            self.assertEqual(self.app.query_one(TabbedContent).active, "mutants")
            self.assertIn(f"id         {MUTANT.id}", text_of(self.app.query_one("#mutant-detail", Static).content))

    async def test_clicking_the_mutation_map_shows_that_mutant_in_the_queue(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            run_two_mutants(self.console)
            await self.settle(pilot)
            await pilot.press("4")
            await pilot.click(MutationMap, offset=(0, 0))
            await pilot.pause()
            self.assertEqual(self.app.query_one(TabbedContent).active, "run")
            self.assertEqual(self.app.query_one("#queue", DataTable).cursor_row, 0)
            self.assertFalse(self.app.following)
            await pilot.press("f")
            self.assertTrue(self.app.following)

    async def test_p_pauses_the_run_before_the_next_mutant(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            await pilot.press("p")
            self.assertTrue(self.console.paused)
            self.assertFalse(self.console.resume.is_set())
            await pilot.press("p")
            self.assertTrue(self.console.resume.is_set())

    async def test_q_quits_only_once_the_run_has_finished(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            with mock.patch.object(self.app, "exit") as exit_app:
                await pilot.press("q")
                exit_app.assert_not_called()
                self.console.run_finished()
                await pilot.press("q")
                exit_app.assert_called_once()

    async def test_ctrl_c_asks_the_runner_to_stop(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            self.console.worker = threading.Thread(target=time.sleep, args=(5,), daemon=True)
            self.console.start_worker()
            await pilot.press("ctrl+c")
            self.assertTrue(self.console.stop_requested.is_set())
            self.assertTrue(self.console.live_state.stopping)

    async def test_a_test_that_was_not_given_every_mutant_has_no_score_in_the_statistics(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            run_two_mutants(self.console)
            self.console.mutant_evaluated(survived(SECOND_MUTANT, "other_tests"), SOURCE, LINE_COVERAGE)
            self.console.mutant_spared(["other_tests"])
            await pilot.press("4")
            await self.settle(pilot)
            tests = self.app.query_one("#stats-tests", DataTable)
            rows = {text_of(row[0]).strip(): row for row in map(tests.get_row_at, range(tests.row_count))}
            self.assertEqual(text_of(rows["other_tests"][1]).strip(), "n/a")
            # A grey bar, where a test given every mutant and killing none of them has a red one.
            self.assertEqual({span.style for span in rows["other_tests"][2].spans if span.end > span.start}, {"grey23"})
            self.assertEqual(text_of(rows["sample_tests"][1]).strip(), "50.0%")

    async def test_the_slowest_mutants_show_a_returned_value_by_what_replaces_it(self) -> None:
        value = Mutant("src/clamp.cpp", 4, 16, SOURCE.index("a;"), "rvr", "a", "(a) == 0")
        async with self.app.run_test(size=SIZE) as pilot:
            self.console.stage_started("Test 1/1: sample_tests")
            self.console.plan([value])
            self.console.mutant_started(0, SOURCE, value)
            self.console.mutant_evaluated(survived(value), SOURCE, LINE_COVERAGE)
            self.console.mutant_finished(0, MutantState.SURVIVED)
            await pilot.press("4")
            await self.settle(pilot)
            slowest = self.app.query_one("#stats-slowest", DataTable)
            self.assertEqual(text_of(slowest.get_row_at(0)[3]).strip(), "… == 0")

    def test_a_row_of_the_statistics_has_the_counts_at_the_right_and_the_survivors_in_red(self) -> None:
        row = self.app.tally_row(Tally("ror", 3, 2, 1), Text("2"))
        name, score, share, mutants, detected, survivors = (cell for cell in row if isinstance(cell, Text))
        self.assertEqual(
            (name.plain, score.plain, mutants.plain, detected.plain, survivors.plain), ("ror", "66.7%", "3", "2", "1")
        )
        self.assertEqual(len(share.plain), 8)
        self.assertEqual((mutants.justify, survivors.justify, survivors.style), ("right", "right", "bold red"))
        *_, none = (cell for cell in self.app.tally_row(Tally("aor", 2, 2, 0)) if isinstance(cell, Text))
        self.assertEqual((none.plain, none.style), ("0", "dim"))

    async def test_the_header_of_a_per_mutant_run_names_the_baseline_and_then_all_tests(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            self.console.stage_started("Baseline 1/2: sample_tests")
            await self.settle(pilot)
            self.assertIn("Baseline 1/2: sample_tests", text_of(self.app.query_one(RunHeader).content))
            self.console.stage_started("Baseline 2/2: other_tests")
            self.console.stage_started("all tests")
            self.console.plan([MUTANT, SECOND_MUTANT])
            self.console.mutant_started(0, SOURCE, MUTANT)
            self.console.status("[1/2] src/clamp.cpp:3:11 [ror] `<` → `<=`  running sample_tests…")
            await self.settle(pilot)
            header = text_of(self.app.query_one(RunHeader).content)
            self.assertIn("all tests  ·  mutant 1/2", header)
            self.assertIn("running sample_tests", header)
            # The last test to be baselined is not the one these mutants belong to.
            self.assertNotIn("other_tests", header)

    async def test_each_row_of_the_header_cuts_its_left_side_only_for_its_own_right_side(self) -> None:
        # At 80 columns the timing is twice as wide as the state of the run above it. The two rows must not share
        # their columns, or the title is cut for a width that only the row below needs.
        async with self.app.run_test(size=(80, 24)) as pilot:
            self.console.stage_started("all tests")
            self.console.plan([MUTANT, SECOND_MUTANT])
            self.console.mutant_started(0, SOURCE, MUTANT)
            self.console.mutant_finished(0, MutantState.KILLED)
            self.console.mutant_started(1, SOURCE, SECOND_MUTANT)
            self.console.eta_estimated(30.0)
            self.console.status("[2/2] src/clamp.cpp:5:7 [aor] `+` → `-`  running sample_tests…")
            await self.settle(pilot)
            header = self.app.query_one(RunHeader)
            position, timing = text_of(header.content, width=header.size.width).splitlines()
            self.assertRegex(timing, r"eta 0:\d\d  ·  0\.0s/mutant$")
            self.assertIn("all tests  ·  mutant 2/2", position)
            self.assertRegex(position, r"running sample_tests$")

    async def test_finishing_the_run_opens_with_every_mutant_once(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            run_two_mutants(self.console)
            self.console.stage_started("Test 2/2: other_tests")
            self.console.plan([MUTANT])
            self.console.run_finished()
            await self.settle(pilot)
            self.assertEqual(self.app.query_one("#queue", DataTable).row_count, 2)
            header = text_of(self.app.query_one(RunHeader).content)
            self.assertIn("all tests", header)
            self.assertIn("finished", header)

    async def test_every_table_fits_its_panel_at_120_columns(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            run_two_mutants(self.console)
            self.console.run_finished()
            await self.settle(pilot)
            for key, tables in (
                ("2", ("#survivor-table", "#survivor-files")),
                ("3", ("#mutant-table",)),
                ("4", ("#stats-files", "#stats-operators")),
            ):
                await pilot.press(key)
                await self.settle(pilot)
                for table_id in tables:
                    table = self.app.query_one(table_id, DataTable)
                    self.assertEqual(table.max_scroll_x, 0, f"{table_id} scrolls sideways")

    async def test_small_terminals_still_render(self) -> None:
        async with self.app.run_test(size=(40, 12)) as pilot:
            run_two_mutants(self.console)
            await self.settle(pilot)
            tabs = self.app.query_one(TabbedContent)
            for key, view in zip("12345", ("run", "survivors", "mutants", "stats", "log"), strict=True):
                await pilot.press(key)
                await pilot.pause()
                self.assertEqual(tabs.active, view)


@unittest.skipUnless(HAS_TEXTUAL, "the TUI needs Textual")
class TuiConsoleTest(unittest.TestCase):
    def test_stopping_raises_keyboard_interrupt_in_the_runner_once(self) -> None:
        console = make_console()
        console.status("working")
        console.request_stop()
        with self.assertRaises(KeyboardInterrupt):
            console.build_output("[1/2] Building")
        console.line("the report after the interruption")
        self.assertIn("the report after the interruption", console.transcript)

    def test_a_stop_is_seen_before_the_next_stage(self) -> None:
        console = make_console()
        console.request_stop()
        with self.assertRaises(KeyboardInterrupt):
            console.stage_started("Baseline 1/2: sample_tests")
        self.assertEqual(console.live_state.stage, "")

    def test_a_paused_run_waits_before_the_next_mutant(self) -> None:
        console = make_console()
        console.plan([MUTANT])
        console.set_paused(True)
        runner = threading.Thread(target=console.mutant_started, args=(0, SOURCE, MUTANT))
        runner.start()
        runner.join(0.3)
        self.assertTrue(runner.is_alive())
        self.assertTrue(console.live_state.waiting)
        console.set_paused(False)
        runner.join(2)
        self.assertFalse(runner.is_alive())
        self.assertEqual(console.live_state.current, 0)

    def test_run_returns_what_the_work_returns_and_replays_the_transcript(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        console = TuiConsole(out, err, headless=True)

        def work() -> int:
            console.heading("Preparing")
            console.warn("test t fails without mutation")
            console.run_finished()
            console.app.call_from_thread(console.app.exit)  # type: ignore[union-attr]
            return 3

        self.assertEqual(console.run(work), 3)
        console.finish()
        console.finish()
        self.assertEqual(out.getvalue(), "\n▸ Preparing\n")
        self.assertEqual(err.getvalue(), "mutant_strain: warning: test t fails without mutation\n")

    def test_an_error_in_the_run_closes_the_tui_and_is_raised(self) -> None:
        console = make_console()

        def work() -> int:
            raise ValueError("no tests selected")

        with self.assertRaisesRegex(ValueError, "no tests selected"):
            console.run(work)

    def test_stopping_the_run_ends_it_with_keyboard_interrupt(self) -> None:
        console = make_console()

        def work() -> int:
            while True:
                console.status("running…")
                time.sleep(0.01)

        threading.Timer(0.5, console.request_stop).start()
        with self.assertRaises(KeyboardInterrupt):
            console.run(work)

    def test_a_new_console_draws_on_the_terminal_and_has_started_nothing(self) -> None:
        console = TuiConsole(io.StringIO(), io.StringIO())
        self.assertIs(console.headless, False)
        self.assertIs(make_console().headless, True)
        self.assertEqual(
            (console.active, console.paused, console.stop_raised, console.worker_started, console.app, console.worker),
            (True, False, False, False, None, None),
        )
        self.assertIs(console.paused, False)
        self.assertIs(console.stop_raised, False)
        self.assertIs(console.worker_started, False)

    def test_the_console_is_an_interactive_one(self) -> None:
        terminal = mock.Mock(spec=io.StringIO)
        terminal.isatty.return_value = True
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertIs(TuiConsole(terminal, io.StringIO()).live, True)

    def test_the_run_is_on_a_thread_that_does_not_keep_the_program_alive(self) -> None:
        console = make_console()

        def work() -> int:
            console.app.call_from_thread(console.app.exit)  # type: ignore[union-attr]
            return 0

        console.run(work)
        assert console.worker is not None
        self.assertEqual(console.worker.name, "runner")
        self.assertIs(console.worker.daemon, True)

    def test_a_tui_that_closes_before_the_run_started_is_an_error_that_says_what_to_try(self) -> None:
        for headless in (True, False):
            console = TuiConsole(io.StringIO(), io.StringIO(), headless=headless)
            with self.subTest(headless=headless), mock.patch.object(LiveApp, "run") as run:
                with self.assertRaises(RuntimeError) as raised:
                    console.run(lambda: 0)
                self.assertEqual(str(raised.exception), "the live TUI closed before the run started; try --ui auto")
                run.assert_called_once_with(headless=headless)

    def test_closing_a_console_that_ran_nothing_only_ends_it(self) -> None:
        console = make_console()
        console.close()
        self.assertIs(console.active, False)
        self.assertFalse(console.stop_requested.is_set())
        self.assertEqual(console.err.getvalue(), "")  # type: ignore[attr-defined]

    def test_closing_while_the_run_is_going_stops_it_and_waits_for_the_sources(self) -> None:
        console = make_console()
        console.worker = mock.Mock(spec=threading.Thread)
        console.worker.is_alive.side_effect = [True, True, True, False]
        console.close()
        self.assertIs(console.active, False)
        self.assertTrue(console.stop_requested.is_set())
        self.assertEqual(console.err.getvalue(), "mutant_strain: stopping the run and restoring the sources…\n")  # type: ignore[attr-defined]
        self.assertEqual(console.worker.join.call_args_list, [mock.call(WORKER_POLL_SECONDS)] * 2)

    def test_closing_after_the_run_ended_says_nothing(self) -> None:
        console = make_console()
        console.worker = mock.Mock(spec=threading.Thread)
        console.worker.is_alive.return_value = False
        console.close()
        self.assertFalse(console.stop_requested.is_set())
        self.assertEqual(console.err.getvalue(), "")  # type: ignore[attr-defined]
        console.worker.join.assert_not_called()


LTO_ON = "fails for the whole build (CMAKE_INTERPROCEDURAL_OPTIMIZATION=ON)"


@unittest.skipUnless(HAS_TEXTUAL, "the TUI needs Textual")
class SafetyNetViewTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.console = make_console()
        self.app = LiveApp(self.console)

    def relax(self, *failures: "RelaxedSafetyNet") -> None:
        relaxed = {failure.net for failure in failures}
        self.console.safety_nets_checked(list(failures), [net for net in SafetyNet if net not in relaxed])

    async def settle(self, pilot: object) -> None:
        self.app.refresh_from_state()
        await pilot.pause()  # type: ignore[attr-defined]

    def drawn_badge(self, header: "RunHeader") -> range:
        """The columns of the header, its padding included, on which the first row shows the safety net badge."""
        badge = " ! 1 safety net off "
        first_row = text_of(header.content, width=header.size.width).splitlines()[0]
        start = first_row.index(badge) + header.content_region.x - header.region.x
        return range(start, start + len(badge))

    async def test_stats_explain_each_relaxed_net_and_why_it_mattered(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            self.relax(
                RelaxedSafetyNet(SafetyNet.ASAN, Level.WARN, ASAN_OFF),
                RelaxedSafetyNet(SafetyNet.LTO, Level.IGNORE, LTO_ON),
            )
            await self.settle(pilot)
            report = text_of(self.app.query_one("#safety", Static).content)
            self.assertIn("asan is off, so a mutant that breaks the code can still pass the tests", report)
            self.assertIn("asan  set to warn, so the run went on with a warning; by default it stops the run", report)
            self.assertIn("lto  set to ignore, so the run went on without a warning", report)
            self.assertIn("fails      in 2 translation unit(s), e.g. src/clamp.cpp", report)
            self.assertIn("why        without AddressSanitizer an out-of-bounds", report)
            self.assertIn("fix        add -fsanitize=address", report)
            self.assertIn("✔ hold: ubsan", report)
            self.assertEqual(self.app.query_one("#safety-box").border_title, "Safety nets: 2 off")

    async def test_nets_that_only_cost_speed_say_survivors_still_count(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            self.relax(RelaxedSafetyNet(SafetyNet.LTO, Level.WARN, LTO_ON))
            await self.settle(pilot)
            report = text_of(self.app.query_one("#safety", Static).content)
            self.assertIn("survivors still point at weak tests", report)

    async def test_every_net_holding_is_one_line(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            self.relax()
            await self.settle(pilot)
            self.assertIn(
                "✔ every safety net holds: asan, ubsan", text_of(self.app.query_one("#safety", Static).content)
            )
            self.assertNotIn("safety net", text_of(self.app.query_one(RunHeader).content))

    async def test_the_header_badge_counts_relaxed_nets_and_opens_their_report(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            self.relax(RelaxedSafetyNet(SafetyNet.ASAN, Level.IGNORE, ASAN_OFF))
            await self.settle(pilot)
            header = self.app.query_one(RunHeader)
            self.assertIn("! 1 safety net off", text_of(header.content))
            await pilot.click(RunHeader, offset=(self.drawn_badge(header).start, 0))
            await pilot.pause()
            self.assertEqual(self.app.query_one(TabbedContent).active, "stats")

    async def test_a_click_beside_or_below_the_badge_opens_nothing(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            self.relax(RelaxedSafetyNet(SafetyNet.ASAN, Level.IGNORE, ASAN_OFF))
            await self.settle(pilot)
            header = self.app.query_one(RunHeader)
            for beside_or_below in ((0, 0), (self.drawn_badge(header).start, 1)):
                await pilot.click(RunHeader, offset=beside_or_below)
                await pilot.pause()
                self.assertEqual(self.app.query_one(TabbedContent).active, "run", beside_or_below)

    async def test_the_badge_takes_clicks_on_the_columns_it_is_drawn_on_and_on_no_other(self) -> None:
        for size in (SIZE, (80, 24)):
            app = LiveApp(self.console)
            async with app.run_test(size=size) as pilot:
                self.relax(RelaxedSafetyNet(SafetyNet.ASAN, Level.IGNORE, ASAN_OFF))
                app.refresh_from_state()
                await pilot.pause()
                drawn = self.drawn_badge(app.query_one(RunHeader))
                clicks = (
                    (drawn.start - 1, "run"),
                    (drawn.start, "stats"),
                    (drawn.stop - 1, "stats"),
                    (drawn.stop, "run"),
                )
                for column, opened in clicks:
                    app.query_one(TabbedContent).active = "run"
                    await pilot.pause()
                    await pilot.click(RunHeader, offset=(column, 0))
                    await pilot.pause()
                    with self.subTest(size=size, column=column, drawn=drawn):
                        self.assertEqual(app.query_one(TabbedContent).active, opened)

    async def test_survivors_carry_a_caution_while_a_bug_hiding_net_is_off(self) -> None:
        async with self.app.run_test(size=SIZE) as pilot:
            self.relax(RelaxedSafetyNet(SafetyNet.ASAN, Level.WARN, ASAN_OFF))
            run_two_mutants(self.console)
            await self.settle(pilot)
            await pilot.press("2")
            await pilot.pause()
            detail = text_of(self.app.query_one("#survivor-detail", Static).content)
            self.assertIn("caution    asan off: this mutant may survive only because of that", detail)


if __name__ == "__main__":
    unittest.main()
