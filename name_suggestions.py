"""Local title suggestions. Only vocabulary below and a local date can reach the UI."""
from collections import Counter
from datetime import datetime
import re


# Prefer a specific deliverable over a generic subject ("接口文档" over "接口").
# Each title contributes at most one vote to a project's theme.
_TOPICS = (
    ("接口文档", "开发文档", r"接口文档|api\s*(?:文档|docs?)|openapi|swagger"),
    ("使用指南", "教程与培训", r"操作手册|使用说明|操作指南|教程|培训|课程|入门|指南|tutorial"),
    ("演示文稿", "汇报材料", r"ppt|幻灯片|演示文稿|slides|powerpoint"),
    ("监控看板", "监控与分析", r"看板|仪表盘|dashboard"),
    ("监控告警", "监控与分析", r"监控|告警|报警|巡检|预警|monitoring|alert"),
    ("统计报表", "数据分析", r"报表|月报|统计图|趋势图|图表|数据分析|数据统计|可视化"),
    ("汇报材料", "汇报材料", r"周报|总结|汇报|报告|复盘|述职|report"),
    ("电子表格", "数据处理", r"表格|电子表|excel|xlsx|csv|工作簿|工作表|公式"),
    ("视频分镜", "视频制作", r"分镜|镜头表|storyboard"),
    ("视频字幕", "视频制作", r"字幕|srt|subtitles?"),
    ("视频脚本", "视频制作", r"剧本|口播|解说词|(?:视频|拍摄|短剧|动画)脚本"),
    ("视频剪辑", "视频制作", r"剪辑|转场|剪映|片头|片尾|合成视频"),
    ("视频素材", "视频制作", r"视频|录像|动画|拍摄|短片|video|mp4"),
    ("音频素材", "音频制作", r"音频|配音|音乐|录音|配乐|音效|audio|mp3"),
    ("封面设计", "视觉设计", r"封面|缩略图|海报|banner"),
    ("图片素材", "视觉设计", r"图片|插图|图像|插画|图标|照片|logo|image"),
    ("社交文案", "社交媒体", r"社媒|社交媒体|短帖|推文|发帖|微博|小红书|公众号|推特|tweet|twitter"),
    ("文章", "内容写作", r"文章|博客|稿件|文案|新闻稿|写作|article|blog"),
    ("翻译稿", "翻译与校对", r"翻译|中译英|英译中|译文|translate"),
    ("会议纪要", "协作记录", r"会议|纪要|例会|meeting"),
    ("测试用例", "软件测试", r"单元测试|回归测试|测试用例|自动化测试|pytest|unittest"),
    ("登录流程", "软件开发", r"登录|登陆|认证|鉴权|授权|login|oauth"),
    ("数据库", "软件开发", r"数据库|数据表|sql|索引|迁移脚本|postgres|redis"),
    ("服务接口", "软件开发", r"接口|api|后端|服务器|微服务|backend"),
    ("网页界面", "软件开发", r"网页|界面|前端|页面|布局|响应式|react|vue|html|css|frontend"),
    ("网站", "网站建设", r"网站|官网|建站|website"),
    ("代码仓库", "软件开发", r"仓库|分支|提交记录|合并请求|github|gitlab|git\b"),
    ("部署流程", "运维管理", r"部署|构建|流水线|打包|docker|nginx|kubernetes|deploy"),
    ("程序代码", "软件开发", r"代码|脚本|编程|程序|软件|python|javascript|typescript|code"),
    ("系统环境", "运维管理", r"环境变量|磁盘|驱动|网络|代理|系统配置|windows|linux"),
    ("文件资料", "资料管理", r"文件|目录|文件夹|压缩包|文档|资料|附件"),
    ("数据", "数据处理", r"数据|字段|去重|导出|导入|清洗"),
    ("任务计划", "计划管理", r"日程|任务计划|计划表|待办|安排|日历"),
)

_ACTIONS = (
    ("排查", r"排查|定位|诊断|为什么|怎么回事|查原因|debug"),
    ("修复", r"修复|解决|纠正|修正|修好|fix"),
    ("优化", r"优化|提速|加速|改进|提升|改良|optimi[sz]e"),
    ("重构", r"重构|refactor"),
    ("检查", r"检查|核对|审核|复核|审查|验收|校对|验证|review|check"),
    ("翻译", r"翻译|中译英|英译中|translate"),
    ("润色", r"润色|改写|重写|扩写|精简|polish|rewrite"),
    ("整理", r"整理|归类|分类|提取|汇总|合并|清理|去重|归档"),
    ("发布", r"发布|推送|发帖|上线|publish"),
    ("分析", r"分析|对比|比较|评估|调研|研究|analy[sz]e"),
    ("配置", r"配置|设置|安装|接入|对接|集成|install"),
    ("搭建", r"搭建|创建|新建|开发|构建|实现|build"),
    ("更新", r"更新|修改|更换|调整|升级|增加|添加|改成|update"),
    ("制作", r"制作|生成|编写|撰写|写一|设计|绘制|做一|create|write"),
)

# Ignore common link and path fragments so an attachment is less likely to
# determine the topic. Safety does not depend on recognizing every such fragment.
_NOISE = re.compile(r"https?://\S+|(?:[A-Za-z]:[\\/]|\\\\|/)\S+|\S+@\S+|[A-Za-z0-9_-]{24,}", re.I)


def _clean(value):
    if not isinstance(value, str):
        return ""
    return _NOISE.sub(" ", value[:4096].rsplit("## My request:", 1)[-1]).casefold()


def _topic(text):
    return next(((label, theme) for label, theme, pattern in _TOPICS if re.search(pattern, text)), ("", ""))


def suggest_thread(text: str, project: str, when: int) -> str:
    """Build a suggestion on demand, never a slice of the input."""
    source = _clean(text)
    label, _ = _topic(source)
    action = next((verb for verb, pattern in _ACTIONS if re.search(pattern, source)), "")
    if not action and re.search(r"报错|异常|失败|无法|打不开|错误|bug|error|failed", source):
        action = "排查"
    if label:
        if label == "翻译稿" and action == "翻译":
            return "翻译与校对"
        return action + label
    try:
        date = datetime.fromtimestamp(when).strftime("%m/%d %H:%M")
    except (ValueError, TypeError, OSError, OverflowError):
        date = ""
    context = _topic(_clean(project))[0]
    name = action + context if context else (action + "任务" if action else "未命名对话")
    return name + (" · " + date if date else "")


def suggest_project(titles: list[str], existing: str) -> str:
    """Use a dominant theme, preserving first-seen order for ties."""
    votes = Counter(_topic(_clean(title))[1] for title in titles)
    votes.pop("", None)
    if votes:
        candidate = votes.most_common(1)[0][0]
    else:
        candidate = _topic(_clean(existing))[1]
    return candidate if candidate != existing else ""
