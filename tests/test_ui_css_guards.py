"""前端 CSS 布局守卫测试：防止 !important 覆盖 [hidden] 导致多模块串页。"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class TestUiCssGuards(unittest.TestCase):
    def test_design_glass_never_overrides_hidden_modules(self):
        css = (ROOT / "workbench" / "design-glass.css").read_text(encoding="utf-8")
        css_no_comments = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        # 必须保留 .mod[hidden] 兜底隐藏
        self.assertRegex(
            css_no_comments,
            r"\.mod\[hidden\]\s*\{[^}]*display\s*:\s*none\s*!important",
            "design-glass.css 必须保留 .mod[hidden] { display: none !important; } 兜底",
        )
        # 所有对 #mod-design / #mod-print / #mod-mockup / #mod-export 强设 display 的规则必须带 :not([hidden])
        for m in re.finditer(r"([^{};]+#mod-(?:design|print|mockup|export)[^{]*)\{([^}]*)\}", css_no_comments):
            selector = m.group(1).strip()
            body = m.group(2)
            if re.search(r"display\s*:\s*(?!none\b)[^;]*!important", body):
                self.assertIn(
                    ":not([hidden])",
                    selector,
                    f"禁止对可能隐藏的模块直接写 display:!important（缺少 :not([hidden])）：{selector}",
                )


if __name__ == "__main__":
    unittest.main()
