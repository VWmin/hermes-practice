# prompt-assembly

hermes 将 prompt 组装分两层，缓存的系统 prompt 和 API 调用时临时插入的 prompt。

## 已缓存的系统 prompt 层

以下内容按顺序组装：

1. agent 身份：（SOUL.md > prompt_builder.py::DEFAULT_AGENT_IDENTITY）、工具/模型指南、编码风格指南
2. 项目上下文：（.hermes.md / AGENTS.md / CLAUDE.md）、git 工作区快照、个人编码风格指南、平台提示（平台是指当前模型要投送到哪个通道，要怎么排版之类）
3. 可变：（技能索引，记忆快照 MEMORY.md）、用户配置快照（USER.md）、外置记忆块、时间戳/模型/会话等、运行环境提示等

## API 调用时

1. 临时的系统提示
2. 预填充消息
3. gateway-derived session context overlays
4. 外部记忆服务

以上内容除了临时的系统提示都放在用户输入后面。这种分离使前缀保持稳定，有益于命中缓存.

临时的系统提示词只是不进缓存，只在构建 Agent 时拼在最后，不代表每次 api 请求都会变更。这种设计是便于执行期间，添加额外的指令给 sub-agent 或者某些一次性的任务。

## 哪些情况会使缓存失效



## 代码实现

组装 prompt 入口：`system_prompt.py::build_system_prompt()`

从 session 存储恢复系统提示词或者新建：`conversation_loop.py::_restore_or_build_system_prompt()`
