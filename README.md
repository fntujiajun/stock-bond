# 股债比价

[打开股债比价](https://fntujiajun.github.io/stock-bond/)

沪深300全收益指数（H00300）除以中债新综合财富指数，按最近 500 个共同交易日计算滚动均值、总体标准差和 z 值。上证指数（000001）仅用于图表对照。

- z ≤ −1.5 为低位，z ≥ +1.0 为高位。区间、占比和首次进入低位的日期均按未舍入数值计算。
- 历史分位为近 500 日中比价不高于当日的比例。历史区间占比以全部完成预热的交易日为分母。
- 页面内嵌完整历史，离线可读。联网打开时会核对同源 `market.json`，仅接受日期更新或同日版本更新的完整快照。

## 自动更新

[每日工作流与日志](https://github.com/fntujiajun/stock-bond/actions/workflows/daily.yml)

周一至周五按北京时间 18:37、19:17、20:07、22:37 计划检查。工作流使用 UTC 表达式。GitHub 的实际启动时间可能推迟。可以从 Actions 手动运行，也可由已授权的外部调度器通过 `workflow_dispatch` 触发 main 分支的 `daily.yml`。

更新由 GitHub Actions 独立完成。单独修改旧版 `data.json` 不会触发行情工作流，构建和网页也不读取该文件。

1. Linux 和 Windows 各自运行离线测试，再从中证指数和中国债券信息网抓取行情。中债在两个官方域名间重试。
2. 沪深300全收益的全量查询落后时，要求近期查询与全量查询至少重叠 5 个交易日，重叠区间日期、收盘价逐日一致，才追加末尾新数据。上证缺口由中证官方数据补齐。所有新增交易日都要有对应的股、债和上证收盘价。
3. 前三轮定时检查中，如果两台构建机均确认仅缺当天的中债或上证行情，保留旧站并等待下轮。22:37 这轮、手动运行及代码推送执行严格检查。历史缺口、同日结果冲突和两台机器都抓取失败时仍会报错。
4. 仅在内容变化时提交。发布后逐字节核对首页与快照。即使仓库内容没变，线上文件不一致也会重新部署。

## 本地开发

使用 Python 3.11+ 和 Node.js 20+，无需安装第三方库。在仓库根目录运行以下命令。

```sh
python -m unittest discover -s tests -v
node --test tests/page.test.js
python scripts/build.py --output-dir _site
```

网页模板位于 `templates/index.html`。抓取、计算、生成和发布校验分别位于 `scripts/market.py`、`scripts/snapshot.py`、`scripts/build.py` 和 `scripts/publish.py`。根目录的 `index.html` 与 `market.json` 为自动生成的文件。

数据来自中证指数官网和中国债券信息网。仅供个人研究，不构成投资建议。
