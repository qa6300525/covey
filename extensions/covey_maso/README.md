# MASO Cowork 普通话题

Bridge 通过回环地址连接已经运行的 MASO Cowork Desktop，使用话题工作目录创建会话。支持接收主回复、跨轮续接、停止，以及通过 Covey 检查点提问。话题会话文件保存 `session_id:agent_id`。轮次的输入 ID、主 Agent 和终态消息 ID 共同确定可交付的回复。

Covey 的规定在 MASO 会话的系统提示中设置一次，聊天消息只发送用户提交的正文。当前时间、检查点和附件路径，以及新给或有变化的记忆、原则、专项记忆和知识条目，每轮写进该会话的本地上下文文件，系统提示要求 MASO 每轮先读。更新前已经建立的会话在下一轮装入系统规定，保留原有的额外系统提示。

部署时在扩展名单启用 `covey_maso`，在 `harnesses.json` 的 `enabled_harnesses` 中加入 `maso`。使用本机配置的端口（默认 19009）；其他端口在该 Harness 的 `args` 里用 `--maso-port` 指定。部署后，在普通话题的启动卡或「换配置」中选择 **MASO Cowork**。菜单列出 Cowork 模型目录中兼容且仍在使用的条目。选「MASO 默认模型」由 Cowork 在创建会话时决定，选具体模型则使用对应的模型键。

停止向主会话发送 `action=abort`，被主人停止的轮次保留会话，下一轮在原会话里接着进行。运行期间通过 SSE 实时上报模型请求、思考与流式回复、工具调用步骤、子 Agent 状态及主 Agent 累计 token 和上下文窗口；Worker 的 token 单独核算仍待支持。模型连接测试调用 `/api/providers/{key}/test`（`default` 先查 `/api/models/default`）。只有普通话题可以运行此后端。
