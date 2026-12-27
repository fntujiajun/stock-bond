# 股债比价

[查看股债比价](https://fntujiajun.github.io/stock-bond/) · [最近运行记录](https://github.com/fntujiajun/stock-bond/actions/workflows/daily.yml) · [公开行情](https://fntujiajun.github.io/stock-bond/market.json)

比价等于沪深300全收益指数（H00300）除以中债新综合财富指数。用含当日的最近 500 个共同交易日计算均值、总体标准差和 z 值。上证指数（000001）仅用于图表对照。

- z ≤ −1.5 为低位，z ≥ +1.0 为高位。统计和首次进入低位的日期由未舍入的值确定。连续进入低位只记一次。
- 分位是最近 500 个共同交易日中比价不高于当日的比例。历史区间占比以全部完成预热的交易日为分母。
- 首页内嵌完整快照。联网打开时只接受同源 `market.json` 中较新、完整且未丢失历史日期的版本。日期以页首为准。

## 自动更新

仅使用 [GitHub Actions](.github/workflows/daily.yml) 构建并发布 GitHub Pages。无需个人电脑、小程序、云函数或手工配置的个人令牌。仓库 Pages 的发布源应保持为 **GitHub Actions**。

| 北京时间（计划） | 检查内容 |
| --- | --- |
| 周一至周五 15:23、18:37、20:07 | 检查最近收盘日，行情尚未齐全或服务暂时不可用时留待下一轮 |
| 周一至周五 22:37 | 最后一轮，未能确认应有交易日的完整行情则报错 |
| 周六和周日 21:17 | 全量复核历史，休市期间保留最近收盘日 |

GitHub 使用 UTC 表达式，[实际启动可能延迟或跳过](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)。程序按运行时的北京时间核对最近收盘日，凌晨和节假日不会误用自然日。下一次成功抓取会补齐缺失交易日。手动运行和相关代码推送均执行完整检查。

1. 根据[上交所休市安排](https://www.sse.com.cn/disclosure/dealinstruc/closed/)计算 2026、2027 年的开市日，其余年份读取并校验深交所月度交易日历。新增日期必须逐日连续，股、债和上证三份行情必须齐全。
2. Linux 和 Windows 各自执行离线测试和行情抓取。两端测试均须通过。中债轮换两个官方域名请求。全量股指落后时，只在近期查询与全量查询重叠至少 5 个交易日且日期和收盘价一致时拼接末尾。
3. 工作日可复用原始行情缓存。缓存必须先完整复算出已有快照，并通过近期行情比对。缓存缺失、损坏或历史修订时转为全量抓取。每轮都核对中债和上证，缓存不对外发布。
4. 单台网络异常时可使用另一台完整结果。两台行情冲突、日期回退、历史缺口、格式错误均阻止发布。若目标日已入库而行情暂不可用，必须再核对线上两份文件才可判定已更新。
5. 只发布 `index.html` 和 `market.json`。先确认本次上传的网页包已出现在 GitHub 清单中，再写回仓库、部署和逐字节核对公开文件。无变化时不重复提交或部署。

## 开发和复核

使用 Python 3.11+ 和 Node.js 20+，无需第三方依赖。在仓库根目录运行以下命令。

```sh
python -m unittest discover -s tests -v
node --test tests/page.test.js
python scripts/build.py --output-dir _site --published-url https://fntujiajun.github.io/stock-bond/
```

模板位于 `templates/index.html`。行情请求、开市日、缓存、快照计算、页面构建和发布校验分别位于 `scripts/market.py`、`sessions.py`、`history.py`、`snapshot.py`、`build.py`、`publish.py`。根目录首页和行情文件由构建脚本生成。

数据来自[中证指数](https://www.csindex.com.cn/)和[中国债券信息网](https://indices.chinabond.com.cn/)。页面仅供个人记录，所列比例为个人示例，不构成投资建议。
