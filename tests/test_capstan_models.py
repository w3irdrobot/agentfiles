"""Model selection: host providers, exclusions, and cross-family diversity."""

from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import models  # noqa: E402


POOL = {
    "excluded": ["codex/gpt-6.2-astra"],
    "models": {
        "claude/claude-opus-5-5": {"family": "anthropic", "thinking": "medium"},
        "codex/gpt-6.2-sol": {"family": "openai", "thinking": "high"},
        "codex/gpt-6.2-astra": {"family": "openai", "thinking": "high"},
        "maple/ergo": {"family": "ergo", "thinking": None},
    },
    "roles": {
        "ticket-qa": ["claude/claude-opus-5-5", "codex/gpt-6.2-sol", "maple/ergo"],
        "legacy": ["codex/gpt-6.2-astra"],
    },
}
ALL_MODELS = set(POOL["models"])


class RecordingChooser:
    """Stands in for `random`: keeps the candidates and takes the first."""

    def choice(self, candidates):
        self.candidates = list(candidates)
        return candidates[0]


def candidates(role, host_models, avoid=()):
    chooser = RecordingChooser()
    models.pick_model(POOL, role, host_models, avoid, chooser)
    return chooser.candidates


class ModelSelectionTests(unittest.TestCase):
    def test_never_picks_an_excluded_model(self):
        with self.assertRaises(models.ModelPoolError):
            models.pick_model(POOL, "legacy", ALL_MODELS)

    def test_only_picks_models_the_host_offers(self):
        on_host = {"claude/claude-opus-5-5", "codex/gpt-6.2-astra"}

        self.assertEqual(candidates("ticket-qa", on_host), ["claude/claude-opus-5-5"])

    def test_never_picks_an_avoided_family(self):
        chosen = candidates("ticket-qa", ALL_MODELS, avoid=["anthropic"])

        self.assertEqual(chosen, ["codex/gpt-6.2-sol", "maple/ergo"])

    def test_fails_clearly_when_nothing_fits(self):
        expected = "no ticket-qa model is both offered on this host and outside families anthropic"
        with self.assertRaisesRegex(models.ModelPoolError, expected):
            models.pick_model(POOL, "ticket-qa", {"claude/claude-opus-5-5"}, ["anthropic"])

    def test_omits_thinking_for_models_without_it(self):
        choice = models.pick_model(POOL, "ticket-qa", {"maple/ergo"})

        self.assertNotIn("thinkingOptionId", choice)


class PoolValidationTests(unittest.TestCase):
    def test_role_listing_an_excluded_model_is_a_problem(self):
        problems = models.pool_problems(POOL)

        self.assertEqual(problems, ["role legacy lists excluded model codex/gpt-6.2-astra"])


if __name__ == "__main__":
    unittest.main()
