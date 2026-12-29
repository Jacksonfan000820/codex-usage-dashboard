import unittest
from datetime import datetime

from name_suggestions import suggest_project, suggest_thread


class NameSuggestionsTests(unittest.TestCase):
    def setUp(self):
        self.when = int(datetime(2025, 5, 8, 14, 3).timestamp())

    def test_topics_and_intents_are_distinct(self):
        for message, expected in [
            ("帮忙修复接口超时", "修复服务接口"),
            ("为什么网页一直报错", "排查网页界面"),
            ("优化数据库的慢查询", "优化数据库"),
            ("制作一份视频分镜", "制作视频分镜"),
            ("整理视频字幕", "整理视频字幕"),
            ("撰写产品使用指南", "制作使用指南"),
            ("改写这篇公众号文章", "润色社交文案"),
            ("编写 API 文档", "制作接口文档"),
            ("对比本月数据报表", "分析统计报表"),
            ("搭建服务器监控看板", "搭建监控看板"),
        ]:
            with self.subTest(expected=expected):
                self.assertEqual(suggest_thread(message, "", self.when), expected)

    def test_no_arbitrary_input_in_title(self):
        private = " ".join(["虚构人名", "1" + "0" * 10, "demo" + "@example.invalid", "dummy_" + "x" * 24])
        path = r"C:\example\database\test.sql"
        message = "请修复登录 " + private + " " + path
        self.assertEqual(suggest_thread(message, private, self.when), "修复登录流程")
        self.assertEqual(suggest_thread(private, path, self.when), "未命名对话 · 05/08 14:03")
        self.assertEqual(suggest_project([private], path), "")
        self.assertEqual(suggest_project(["修复登录 " + private], path), "软件开发")

    def test_fallbacks(self):
        self.assertEqual(suggest_thread("", "demo_video", self.when), "视频素材 · 05/08 14:03")
        self.assertEqual(suggest_thread("继续", "", 10**30), "未命名对话")
        self.assertLessEqual(len(suggest_thread("文章" * 5000, "测试", self.when)), 32)
        self.assertEqual(suggest_thread("视频.mp4\n## My request:\n检查网页", "", self.when), "检查网页界面")

    def test_project_themes(self):
        titles = ["会议纪要", "整理素材", "视频脚本", "字幕校对", "新闻稿"]
        self.assertEqual(suggest_project(titles, ""), "视频制作")
        self.assertEqual(suggest_project(titles, "视频制作"), "")
        self.assertEqual(suggest_project([], "draft-frontend"), "软件开发")
        self.assertEqual(suggest_project([], "20250508-1234"), "")
