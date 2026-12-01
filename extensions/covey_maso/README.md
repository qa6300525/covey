# MASO Cowork 普通话题

Bridge 通过回环地址连接已经运行的 MASO Cowork Desktop，使用话题工作目录创建会话。支持接收主回复、跨轮续接、停止，以及通过 Covey 检查点提问。话题会话文件保存 `session_id:agent_id`。轮次的输入 ID、主 Agent 和终态消息 ID 共同确定可交付的回复。

Covey 的规定在 MASO 会话的系统提示中设置一次，聊天消息只发送用户提交的正文。检查点和附件路径等本轮信息保存在该会话的本地上下文文件里，MASO 可按需读取。更新前已经建立的会话在下一轮装入系统规定，保留原有的额外系统提示。

部署时在扩展名单启用 `covey_maso`，在 `harnesses.json` 的 `enabled_harnesses` 中加入 `maso`。使用本机配置的端口（默认 19009）；其他端口在该 Harness 的 `args` 里用 `--maso-port` 指定。部署后，在普通话题的启动卡或「换配置」中选择 **MASO Cowork**。菜单列出 Cowork 模型目录中兼容且仍在使用的条目。选「MASO 默认模型」由 Cowork 在创建会话时决定，选具体模型则使用对应的模型键。

停止向主会话发送 `action=abort`，被主人停止的轮次保留会话，下一轮在原会话里接着进行。主 Agent 每次模型响应都有用量时，完成的轮次按响应 ID 去重累计输入和输出 token。Worker 的 token 单独核算仍待支持。只有普通话题可以运行此后端。
