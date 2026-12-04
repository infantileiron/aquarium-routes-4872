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
