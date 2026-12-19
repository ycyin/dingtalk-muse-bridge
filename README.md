# dingtalk-muse-bridge

**把 Muse（Meta 的个人 AI 助理）接进钉钉。**

走钉钉官方企业内部应用机器人 + Stream 长连接：不用公网 IP、不用内网穿透、
不用扫码续登录。你在钉钉单聊机器人，它秒回；群里 @ 它也能回。

回复走钉钉 AI 流式卡片：消息一到立刻出一张「正在生成中」卡片，
回复生成完原地更新成正文（带你的提问 query）；建卡失败自动回退普通
Markdown 消息，不丢回复。

## 原理

```
你在钉钉发消息
  → 钉钉 Stream 长连接推给 listener.py（官方 dingtalk-stream SDK）
  → listener 立刻建「正在生成中」AI 卡片，消息写入 state/pending.json 队列
  → Muse hook（每约 5 秒轮询）发现队列，唤醒 worker
  → worker 组织回复，调用 reply.py --card <id> 原地更新卡片正文
     （卡片更新失败则回退 sessionWebhook 普通 Markdown）
```

只有主人白名单（`data/owner.json`）里的人能唤醒 Muse；名单外消息
直接丢弃（ID 记进 `state/unknown_senders.json` 待人工确认）。
没绑定主人时默认拒绝所有人。

## 前置条件

- 一个钉钉组织（企业/团队）。个人可以自己在钉钉里创建团队，
  创建者默认是管理员，标准版免费——不需要真有一家公司。
  注意：机器人可见范围只限组织成员，纯个人好友群/外部群加不进去；
  群聊里机器人只能收到 @ 它的消息（平台硬限制），单聊不受影响。
- 组织管理员或开发者权限，能在钉钉开放平台建企业内部应用。
- 一台能跑 Python 3.10+ 的机器（就是 Muse 所在的那台）。

## 第一步：在钉钉开放平台建机器人

1. 打开 [钉钉开放平台](https://open-dev.dingtalk.com)，选你的组织，
   「应用开发 → 企业内部应用 → 创建应用」，填名称和图标
   （比如 `Muse Bot`）。
2. 进应用详情，左侧「添加应用能力」→ 添加 **机器人**。
3. 机器人配置里，消息接收模式选 **Stream 模式**，保存。
   （不要用群「自定义机器人」Webhook，那个只能单向推送、不能单聊。）
4. 「版本管理与发布」→ 创建新版本 → 发布。**不发布机器人不生效。**
5. 在应用详情页记下 **ClientId（AppKey）** 和 **ClientSecret（AppSecret）**，
   后面填进本地配置。Secret 不要发到任何聊天里，只填本地文件。

## 第二步：开通权限

应用详情 → 「权限管理」，开通以下权限（缺哪个对应功能就静默失败）：

| 权限 | 用途 |
|---|---|
| `qyapi_robot_sendmsg` | 企业机器人发送消息（普通 Markdown 回复/回退） |
| `Card.Instance.Write` | 创建并投放互动卡片实例（「正在生成中」卡片） |
| `Card.Streaming.Write` | AI 卡片流式更新（把正文写进卡片 content） |

开通后如果提示需要重新发布版本，照做。

## 第三步：建 AI 卡片模板（可选，但强烈推荐）

不建模板也能用：回复走普通 Markdown，只是没有「正在生成中」卡片。
要卡片，按下面建模板，变量名必须与代码一致：

1. 钉钉开放平台 → 「开放能力 → 模板管理 → 创建模板」，
   卡片类型选 **消息卡片**，场景选 **AI 卡片**，关联上面那个应用。
2. 模板需要绑定这些变量（在卡片搭建器里把组件的数据源绑到同名变量）：

   | 变量 | 类型 | 含义 |
   |---|---|---|
   | `query` | 文本 | 用户的提问，显示在卡片顶部 |
   | `content` | **AI 流式文本组件** | 回复正文（Markdown）。必须是流式组件，见下方踩坑 |
   | `progress` | 数字 | 生成中 20，完成 100 |
   | `preparations` | 数组 `[{name, progress}]` | 步骤列表，如「正在生成回复 60→100」 |
   | `charts` | 数组 | 图表，本桥传空数组 `[]` |
   | `commandList` | 数组 | 指令列表，本桥传空数组 `[]` |
   | `config` | 对象 | `{"autoLayout": true}` |
   | `lastMessage` | 文本 | 消息列表/搜索里展示的摘要 |

   代码还会同时发送 `answer` / `msgContent` / `staticMsgContent` /
   `reasoning` / `hasReasoning` / `flowStatus` 等别名字段，兼容钉钉
   官方 AI 卡片模板的那套变量；模板里没绑的字段会被忽略。
3. 保存并 **发布** 模板，记下模板 ID（形如
   `xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx.schema`）。

## 第四步：部署桥

```bash
git clone <本仓库> ~/workspace/dingtalk-bridge
cd ~/workspace/dingtalk-bridge
python3 -m venv venv
venv/bin/pip install -r requirements.txt

# 填凭证（从示例复制后编辑，文件权限收紧）
cp data/config.example.json data/config.json
chmod 600 data/config.json
# 编辑 data/config.json，填 client_id / client_secret

# 用卡片的话再填模板 ID
cp data/card.example.json data/card.json
chmod 600 data/card.json
# 编辑 data/card.json，填 card_template_id
```

> 同一套 ClientId/Secret 只能一处连 Stream。如果这套凭证之前被别的
> 智能体（如 AION、AstrBot）在用，先停掉那边，两边同时连会抢消息。
> 复用旧机器人凭证是完全可以的，不必新建。

## 第五步：注册 Muse hook 并绑定主人

1. 把 `examples/muse-hook/dingtalk-watch.sh` 注册成 Muse 事件 hook
   （轮询间隔约 5 秒），prompt 用 `examples/muse-hook/hook-prompt.md`
   里的整段。hook 脚本同时负责拉起/守护 `listener.py`（进程死了
   下一轮轮询自动重启），不需要另外配 systemd。
2. 打开主人绑定窗口（10 分钟内有效）：

   ```bash
   venv/bin/python bind.py
   ```

3. 在钉钉里找到你的机器人，发一句话。第一个发信的人成为主人
   （写入 `data/owner.json`），这条消息也会被正常回复。
   超时没发就重跑 `bind.py`。换主人：删掉 `data/owner.json` 再绑。

## 文件说明

| 文件 | 作用 |
|---|---|
| `listener.py` | Stream 长连接收消息 → 建卡 → 入队 `state/pending.json` |
| `card.py` | AI 卡片建卡/完成更新（含流式写正文） |
| `reply.py` | 回复入口：优先原地更新卡片，失败回退 sessionWebhook |
| `bind.py` | 打开 10 分钟主人绑定窗口 |
| `data/config.json` | 凭证（0600，永不提交） |
| `data/card.json` | 卡片模板 ID（不配则不用卡片） |
| `data/owner.json` | 主人白名单（绑定后生成） |
| `examples/muse-hook/` | Muse hook 轮询脚本 + prompt 模板 |

## 踩过的坑

- **卡片 query 有内容、正文空白**：正文 `content` 是 AI 流式组件，
  普通的卡片实例更新（`PUT /v1.0/card/instances`）只能写
  query/progress 等普通变量，写不进流式组件——接口还返回成功。
  正文必须走流式接口 `PUT /v1.0/card/streaming`
  （`key="content"`、`isFull=true`、`isFinalize=true`）。
  本桥 `card.py` 的 `finish_card` 已按此实现。
- **cardParamMap 的值必须全是字符串**：数字、数组、对象都要
  JSON 编码成字符串再传，代码里已统一处理。
- **完成态先普通更新、再流式 finalize**：顺序反了会被终态锁定。
- **单聊投递参数**：`openSpaceId=dtv1.card//IM_ROBOT.<staffId>`，
  `userIdType=1`（staffId），`robotCode` 就是应用的 ClientId。
- **sessionWebhook 会过期**：回复失败先看是不是 webhook 过期，
  不要盲目重试（可能重复发送）。
- **群聊只收 @ 消息**，且机器人只能进组织内的群——这是平台限制，
  不是桥的 bug。

## 安全

- 凭证只存本地 `data/config.json`（0600），`.gitignore` 已排除
  `data/config.json`、`data/card.json`、`data/owner.json` 和整个
  `state/`、`venv/`。提交前再用 `git status` 确认一遍。
- 主人白名单在代码层强制；绑定窗口只有 10 分钟且只能绑一次，
  绑完即关。陌生人消息不入队、不唤醒。
- 本桥是独立机器人身份，看不到你个人钉钉的聊天和联系人。

## License

MIT
