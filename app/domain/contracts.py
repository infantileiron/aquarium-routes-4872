PROFILE = {
    "title": "浅屿水族馆·无障碍语音游线实验",
    "summary": "浅屿水族馆用语音导览安排不同主题展缸路线，值班人员在展缸限流时保留可听的回退路线。",
    "direction": "推荐实验分流",
    "object": "访客语音导览路线",
    "outcome": "带实验组别与回退缘由的路线卡",
    "workflow": [
        "09:20 馆员核对鱼群、珊瑚与水母甲板三类讲解点，以及临时绕行线路。",
        "09:35 维护无障碍标记和语音语言，登记本班封闭点。",
        "10:00 同一访客按稳定散列进入听线实验；占用同层实验的访客沿用展馆默认路线。",
        "10:10 优先约束语言、无障碍和可用时间，再由组别挑选讲解顺序。",
        "11:30 记录实际发放与到访事件，系统只统计同一次发放对应的实际到访。",
        "14:00 值班人员可切换停实验策略，全部访客经可用的默认音频游线参观。",
    ],
}

RECORDS = [
    {"id": "SH-reef", "kind": "route", "name": "珊瑚礁慢听", "minutes": 28, "step_free": True,
     "languages": ["zh", "en"], "stops": ["圆窗", "珊瑚缸"], "themes": ["reef"], "default_rank": 1},
    {"id": "SH-jelly", "kind": "route", "name": "水母听潮", "minutes": 19, "step_free": True,
     "languages": ["zh", "en"], "stops": ["圆窗", "水母幕"], "themes": ["jelly"], "default_rank": 2},
    {"id": "SH-above", "kind": "route", "name": "上层鱼群台", "minutes": 16, "step_free": False,
     "languages": ["zh"], "stops": ["上层楼梯", "鱼群厅"], "themes": ["shoal"], "default_rank": 3},
    {"id": "SH-quiet", "kind": "route", "name": "静行浅池", "minutes": 12, "step_free": True,
     "languages": ["zh"], "stops": ["浅池"], "themes": ["reef", "quiet"], "default_rank": 4},
]

POLICY = {"experiment": "audio-themes", "salt": "east-tanks-v1", "treatment_percent": 50,
          "enabled": True, "closed_stops": [], "fallback_ids": ["SH-reef", "SH-jelly", "SH-quiet", "SH-above"]}
OTHER_POLICY = {**POLICY, "enabled": False, "closed_stops": ["珊瑚缸"]}
COMMANDS = {
    "issue_route": "登记访客本次实际领用的语音游线",
    "complete_stop": "登记已发放游线上的真实到访点",
    "set_stop": "开闭一个真实展缸讲解点",
    "reroute_route": "原导览单中途闭馆时，从最后听完的展缸接续推荐并发放余程",
    "reroute": "reroute_route 的兼容别名",
    "continue_route": "reroute_route 的兼容别名",
}
# 访客侧自助工作流命令：viewer 角色即可调用；set_stop 等馆员开闭点操作仍需编辑/发布权限。
VIEWER_COMMANDS = ("issue_route", "complete_stop", "reroute_route", "reroute", "continue_route")
REROUTE_COMMANDS = ("reroute_route", "reroute", "continue_route")
DEMOS = [
    ({"visitor": "CARD-257", "language": "en", "minutes": 20, "step_free": True, "themes": ["jelly"]}, "SH-jelly"),
    ({"visitor": "CARD-258", "language": "zh", "minutes": 15, "step_free": True, "themes": ["reef"]}, "SH-quiet"),
    ({"visitor": "CARD-259", "language": "en", "minutes": 10, "step_free": True}, None),
]
