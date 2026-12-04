# 浅屿水族馆·无障碍语音游线实验

浅屿水族馆用语音导览安排不同主题展缸路线，值班人员在展缸限流时保留可听的回退路线。

## 本地运行

运行环境为 Python 3.11.2。只使用标准库，SQLite 以 WAL 模式保存状态。

```sh
python3 -m app seed
python3 -m app demo
python3 -m app deltas --limit 4
python3 -m app --actor demo-viewer --role viewer search examples/query.json
python3 -m app --actor demo-viewer --role viewer search examples/dirty-query.json
python3 -m app operate examples/operation.json --key sample-operation
python3 -m unittest
```

正常样例首条结果为 `SH-jelly`。异常样例结果为空或需澄清。

## 中途闭馆的余程接续（reroute）

访客已听完原导览单上的某个展缸、下一缸临时关闭时，用 `reroute_route`（别名 `reroute`、`continue_route`）为**原导览单**推荐余程：

```json
{
  "command": "reroute_route",
  "payload": {
    "visitor": "CARD-257",
    "issue_ref": "本表发放时的单号",
    "reroute_ref": "本次改线单号（重试幂等键）",
    "remaining_minutes": 15
  },
  "expected_generation": 4
}
```

规则：

- 从原单最后一个已登记到访的展缸接续，已听点不进入余程；语言、无障碍标记继承原发放单快照，时间按 `remaining_minutes`（缺省用原单预算扣除已听段估时）校验余程段耗时。
- 排序先保原定未听展缸，再优先与最后听完点同锚点、绕行短的路线；候选必须与当前 `closed_stops` 不相交（闭馆与改线并发时以本次读取的已发布策略为准）。
- 同一 `reroute_ref` 重试只返回同一余程，不重复发放；换幂等键重试同样命中业务幂等。
- 余程发放后若其所经展缸被 `set_stop` 关闭，该余程被标记 `invalidated` 且终态失效；同单号再请求只返回 `status=invalidated`、不返回余程也不补发，需用新 `reroute_ref` 按当前闭馆状态重算。
- 改线后迟到的 `complete_stop` 仍挂在原发放单上，实验组别取原单快照（如 CARD-257 稳定散列为 `control`），不受后续策略切换影响。
- 没有候选同时满足硬约束时返回 `status=no_route` 与逐路线排除缘由，不发放新单，原导览单与到访进度原样保留。

一键复现「CARD-257 听完圆窗、水母幕关闭」的完整接续、重试、失效、无路与迟到归属链路：

```sh
python3 scripts/run_reroute_scenario.py --report /tmp/reroute-report.json
```

该场景在仅关闭水母幕、剩余 20 分钟时推荐 `SH-reef 珊瑚礁慢听` 的接续段 `[珊瑚缸]`（段估时约 14 分钟；剩余不足 14 分钟时按硬约束返回无路可接）；随后关闭珊瑚缸会使该余程失效。

## 业务流程

- 09:20 馆员核对鱼群、珊瑚与水母甲板三类讲解点，以及临时绕行线路。
- 09:35 维护无障碍标记和语音语言，登记本班封闭点。
- 10:00 同一访客按稳定散列进入听线实验；占用同层实验的访客沿用展馆默认路线。
- 10:10 优先约束语言、无障碍和可用时间，再由组别挑选讲解顺序。
- 11:30 记录实际发放与到访事件，系统只统计同一次发放对应的实际到访。
- 14:00 值班人员可切换停实验策略，全部访客经可用的默认音频游线参观。

## HTTP 服务

设置三个不同的 CATALOG_*_TOKEN 后运行 `python3 -m app serve --seed`。使用 Docker 时，也可运行 `docker compose up --build`。默认绑定同机的 8000 端口。

可用接口见 [HTTP 字段](docs/http.md)，上线与回滚规则见 [变更发布](docs/releases.md)。
