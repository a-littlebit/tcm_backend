# 文档索引

本页是推理仓库的文档入口：先读当前文档了解现状，历史归档仅用于追溯实施过程。

## 当前文档

| 文档 | 看什么 |
| --- | --- |
| [README.md](../README.md) | 项目定位、快速开始、目录结构、测试与文档导航，从零上手先读这里。 |
| [docs/architecture.md](architecture.md) | 请求生命周期、Agent 状态机、辨证算法、召回与安全、前后端数据流、离线三步与 2C2G 预算。 |
| [docs/api.md](api.md) | HTTP 接口清单、登录与会话归属、Agent 工具的 SSE 帧与错误码。 |
| [docs/offline.md](offline.md) | 发布包格式、manifest 字段、bootstrap 幂等性与失败语义。 |
| [docs/decisions.md](decisions.md) | 关键取舍与支撑数字（来自原型实验），解释「为什么这么定」。 |
| [docs/agent-feedback-2026-11-24.md](agent-feedback-2026-11-24.md) | 一次真实医生会话的 12 条反馈及逐条核验，记录 Agent 体验的改进来源。 |
| [docs/design/2026-12-02-need-ranking.md](design/2026-12-02-need-ranking.md) | 待实施设计：按 need 排序、唯一证型出方、多证成立转人工鉴别。 |

## 历史归档

- [docs/archive/plans/](archive/plans/)：各功能的实施计划与执行记录。
- [docs/archive/specs/](archive/specs/)：各功能的设计规格。

以上是实施过程记录，**不作为当前行为依据**；当前行为以「当前文档」和代码为准。

## 资产获取

网盘包：`tcm_inference_backend_assets_2026-11-30.zip`。[百度网盘 tcm_netdisk](https://pan.baidu.com/s/1TCW1O7FQbFr1inlm1aJPLg?pwd=sd2q)，提取码 `sd2q`；解压到工作区根目录。
