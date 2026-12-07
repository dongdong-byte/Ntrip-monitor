"""mail_style.css 인라인 테스트."""

import re
import unittest
from unittest import mock

import mail_preview
import mail_report
import mail_style
from mail_style import inline_css, parse_css


class ParseCssTests(unittest.TestCase):
    def test_tags_classes_comments_and_groups(self):
        sheet = parse_css("""
            /* 주석 */
            h1 { font-size: 22px; margin: 0; }
            p, li { font-size: 13px }
            .bad { color: #b42318; }
        """)
        self.assertEqual(sheet.tags["h1"], {"font-size": "22px", "margin": "0"})
        self.assertEqual(sheet.tags["li"], {"font-size": "13px"})
        self.assertEqual(sheet.classes, [("bad", {"color": "#b42318"})])

    def test_unsupported_selector_is_rejected(self):
        for css in (".mail td { color: red; }", "a:hover { color: red; }",
                    "@media (max-width: 600px) { p { color: red; } }"):
            with self.subTest(css=css), self.assertRaises(ValueError):
                parse_css(css)

    def test_bad_declaration_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_css("p { font-size 13px; }")


class InlineCssTests(unittest.TestCase):
    SHEET = parse_css("""
        td { font-size: 13px; color: #000; }
        .cell { padding: 4px; }
        .bad { color: #b42318; }
    """)

    def test_tag_then_class_then_existing_style(self):
        html = inline_css('<td colspan="2" class="bad cell" style="padding:9px">x</td>', self.SHEET)
        self.assertEqual(
            html,
            '<td colspan="2" style="font-size:13px;color:#b42318;padding:9px">x</td>',
        )

    def test_class_order_follows_css_file_not_attribute(self):
        sheet = parse_css(".a { color: red; } .b { color: blue; }")
        self.assertIn("color:blue", inline_css('<p class="b a">x</p>', sheet))

    def test_unstyled_tags_are_left_alone(self):
        self.assertEqual(inline_css("<strong>x</strong><br>", self.SHEET), "<strong>x</strong><br>")

    def test_quotes_in_values_are_safe(self):
        sheet = parse_css("""p { font-family: "Malgun Gothic", 'Arial'; }""")
        html = inline_css("<p>x</p>", sheet)
        self.assertIn("&quot;Malgun Gothic&quot;", html)
        self.assertRegex(html, r'^<p style="[^"]*">x</p>$')


class ReportStyleTests(unittest.TestCase):
    def html(self):
        return mail_report.build_html_report(
            mail_preview.sample_outcomes(), mail_preview.SAMPLE_RUN_TIME
        )

    def test_no_class_attribute_reaches_the_mail(self):
        self.assertNotIn("class=", self.html())

    def test_heading_sizes_shrink_down_to_body_text(self):
        html = self.html()

        def size(pattern):
            found = re.search(pattern + r'[^>]*style="[^"]*font-size:(\d+)px', html)
            self.assertIsNotNone(found, pattern)
            return int(found.group(1))

        h1, h2, h3, h4 = size("<h1"), size("<h2"), size("<h3"), size("<h4")
        body = size("<li")
        self.assertGreater(h1, h2)
        self.assertGreater(h2, h3)
        self.assertGreater(h3, h4)
        self.assertGreater(h4, body)
        self.assertEqual(size("<td"), body)

    def test_every_text_tag_has_an_explicit_font_size(self):
        # 메일 앱마다 기본 글자 크기가 달라서, 글이 들어가는 태그는 크기를 직접 가진다.
        for tag in re.findall(r"<(?:h\d|p|li|td|th)\b[^>]*>", self.html()):
            self.assertIn("font-size:", tag)

    def test_broken_css_still_builds_mail_without_style(self):
        with mock.patch.object(mail_style, "load_stylesheet", side_effect=ValueError("broken")), \
             self.assertLogs("gnss_crawler", level="ERROR"):
            html = self.html()
        self.assertIn("NTRIP Caster 점검 현황", html)
        self.assertNotIn("class=", html)


if __name__ == "__main__":
    unittest.main()
