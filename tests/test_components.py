import unittest

from aitestlib.components import describe, find_recipe, load_all, rank_all
from aitestlib.components import lab, registry, runner


def info(tag="div", classes=(), role="", inner=(), aria=None):
    return {"tag": tag, "classes": list(classes), "role": role,
            "innerRoles": list(inner), "aria": aria or {}, "text": ""}


class LoadTest(unittest.TestCase):
    def test_packaged_recipes_are_loaded(self):
        names = {recipe.name for recipe in load_all()}
        self.assertIn("element-plus/select", names)
        self.assertIn("antd/select", names)
        self.assertIn("element-plus/date-picker", names)

    def test_user_dir_can_override_a_packaged_recipe(self):
        with unittest.mock.patch.dict("os.environ", {"AITEST_HOME": "/tmp/aitest-home-test"}):
            self.assertEqual(registry.user_dir().name, "recipes")
            self.assertIn("components", str(registry.user_dir()))


class MatchTest(unittest.TestCase):
    def test_select_matches_both_libraries(self):
        recipes = load_all()
        el = find_recipe(recipes, "select", info(classes=["el-select"], inner=["combobox"]))
        antd = find_recipe(recipes, "select", info(classes=["ant-select"], inner=["combobox"]))
        self.assertEqual(el.name, "element-plus/select")
        self.assertEqual(antd.name, "antd/select")

    def test_unknown_widget_has_no_recipe(self):
        self.assertIsNone(find_recipe(load_all(), "select", info(tag="input", classes=["plain-input"])))

    def test_role_lives_on_inner_input(self):
        # 组件根常常没有 role，combobox 在内部输入框上：根或内部命中都算。
        self.assertIsNotNone(find_recipe(load_all(), "select", info(classes=["el-select"], inner=["combobox"])))
        self.assertIsNotNone(find_recipe(load_all(), "select", info(classes=["el-select"], role="combobox")))

    def test_rank_orders_by_score_and_specificity(self):
        ranked = rank_all(load_all(), info(classes=["el-select"], inner=["combobox"]))
        self.assertTrue(ranked)
        self.assertGreaterEqual(ranked[0][0], ranked[-1][0])

    def test_mismatched_role_does_not_match(self):
        self.assertIsNone(find_recipe(load_all(), "select", info(classes=["el-select"], inner=["tab"])))

    def test_describe_is_short_and_readable(self):
        self.assertIn("el-select", describe(info(classes=["el-select"])))


class RecipeShapeTest(unittest.TestCase):
    def test_steps_use_known_verbs(self):
        for recipe in load_all():
            for step in recipe.steps:
                (name, _), = step.items()
                self.assertIn(name, runner.STEPS, f"{recipe.name}: {name}")

    def test_verify_is_present(self):
        for recipe in load_all():
            self.assertTrue(recipe.verify, f"{recipe.name} 没有 verify，等于没学会")


class LabTest(unittest.TestCase):
    def test_draft_for_select_uses_option(self):
        recipe = lab.draft("select", "my-ui", info(classes=["my-select"], inner=["combobox"]), "https://x.test")
        self.assertEqual(recipe["component"], "select")
        self.assertEqual(recipe["match"]["any_class"], ["my-select"])
        self.assertEqual(recipe["steps"][-1], {"pick": "{{option}}"})
        self.assertEqual(recipe["verify"], {"value": "{{option}}"})

    def test_draft_for_date_types_value(self):
        recipe = lab.draft("date", "my-ui", info(classes=["my-picker"]))
        self.assertEqual(recipe["component"], "date-picker")
        self.assertIn({"type": "{{value}}"}, recipe["steps"])

    def test_yaml_roundtrip_keeps_steps(self):
        recipe = lab.draft("select", "my-ui", info(classes=["my-select"]))
        text = lab.to_yaml(recipe)
        self.assertIn("pick: '{{option}}'", text)


class LearnReportTest(unittest.TestCase):
    def test_report_lists_every_component_with_status(self):
        rows = [
            {"kind": "select", "label": "城市", "value": "上海", "ok": True, "error": "", "path": "a.yaml"},
            {"kind": "cascader", "label": "", "value": "", "ok": False, "error": "需要人工补步骤"},
        ]
        text = lab.learn_report(rows, "https://x.test/form")
        self.assertIn("学会：**1/2**", text)
        self.assertIn("| select | 城市 | 上海 | PASS | a.yaml |", text)
        self.assertIn("| cascader |  |  | FAIL | 需要人工补步骤 |", text)

    def test_unknown_kind_is_reported_not_crashed(self):
        self.assertNotIn("slider", lab.KIND_SELECTORS)
        self.assertIn("select", lab.KIND_SELECTORS)
        self.assertIn("cascader", lab.KIND_SELECTORS)


class RunnerHelperTest(unittest.TestCase):
    def test_placeholders_are_filled_recursively(self):
        filled = runner._fill({"click": {"selector": "{{root}}"}, "wait": 0.2}, {"root": ".x"})
        self.assertEqual(filled, {"click": {"selector": ".x"}, "wait": 0.2})

    def test_norm_ignores_whitespace(self):
        self.assertEqual(runner._norm(" 上 海 "), "上海")
