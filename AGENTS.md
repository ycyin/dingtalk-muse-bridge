# AGENTS.md — 给部署本桥的 Muse

用户让你把钉钉接入 Muse 时，按这个流程自己完成，只在需要用户
操作钉钉后台/发消息时才停下来等他：

1. 先确认前提：用户有没有钉钉组织（没有就让他先在钉钉里建个团队，
   个人可建、免费、创建者即管理员）；是新建机器人还是复用已有
   凭证（复用则确认旧服务已停，同一凭证两处连 Stream 会抢消息）。
2. 引导用户在钉钉开放平台建企业内部应用 + 机器人能力（Stream 模式）
   并发布，开通 `qyapi_robot_sendmsg`、`Card.Instance.Write`、
   `Card.Streaming.Write` 三个权限。步骤细节见 README 第一步、第二步。
3. 凭证只让用户填进本地 `data/config.json`（0600），不要让他在
   聊天里发 Secret，也不要把凭证写进记忆或复述出来。
4. 问用户要不要 AI 流式卡片。要的话引导他按 README 第三步建模板
   （变量名必须一致，`content` 必须是 AI 流式文本组件），把模板 ID
   填进 `data/card.json`（`data/config.json` 里 `use_card` 默认
   true）。不要卡片就在 `data/config.json` 设 `"use_card": false`，
   直接回普通消息，`reply_format` 可选 `"markdown"`（默认）或
   纯文本 `"text"`；改配置对下一条消息生效、不用重启。旧配置
   不写这两个字段时默认卡片模式，向后兼容。收到/回复完打在用户
   原消息上的标签文字同理可配：`processing_reaction`（默认
   `"处理中"`）、`done_reaction`（默认 `"OK"`），设 `""` 关闭
   对应标签；不写则用默认值。
5. 建 venv 装依赖，注册 `examples/muse-hook/dingtalk-watch.sh` 为
   Muse 事件 hook（轮询约 5 秒，prompt 用同目录 `hook-prompt.md`）。
6. 跑 `bind.py` 打开 10 分钟绑定窗口，让用户在钉钉给机器人发一句话
   完成主人绑定，并实测一条完整回复（卡片模式先「正在生成中」、
   后原地更新正文；非卡片模式直接收到一条 Markdown/纯文本）。
7. 实测通过后告诉用户结果和日常注意事项：群里只能收 @ 消息、
   机器人只能进组织内群、凭证不要再给别的服务同时用。

排障先看 README「踩过的坑」，尤其是卡片正文空白那条。
