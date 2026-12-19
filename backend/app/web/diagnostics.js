const labels = {
  COMPILE_ERROR: "编译失败",
  COMPILE_MISSING_HEADER: "缺少头文件",
  COMPILE_UNDECLARED_IDENTIFIER: "标识符未声明",
  COMPILE_SYNTAX_ERROR: "语法错误",
  COMPILE_TYPE_ERROR: "类型错误",
  COMPILE_LINK_ERROR: "链接错误",
  ASAN_HEAP_BUFFER_OVERFLOW: "堆缓冲区越界",
  ASAN_STACK_BUFFER_OVERFLOW: "栈缓冲区越界",
  ASAN_GLOBAL_BUFFER_OVERFLOW: "全局缓冲区越界",
  ASAN_USE_AFTER_FREE: "释放后访问",
  ASAN_INVALID_FREE: "无效的内存释放",
  ASAN_MEMORY_ERROR: "ASan 内存错误",
  UBSAN_ARRAY_BOUNDS: "数组下标越界",
  UBSAN_NULL_POINTER: "空指针访问",
  UBSAN_INTEGER_OVERFLOW: "整数溢出",
  UBSAN_ALIGNMENT: "内存对齐错误",
  UBSAN_UNDEFINED_BEHAVIOR: "未定义行为",
  LSAN_MEMORY_LEAK: "内存泄漏",
  FILE_OPEN_FLAGS_FAILED: "文件打开标志未通过",
  HEAP_API_FAILED: "堆内存分配与释放检查未通过",
  RACE_CHECK_FAILED: "线程同步检查未通过",
  HELGRIND_DATA_RACE: "可能存在数据竞争",
  HELGRIND_LOCK_ERROR: "锁操作违规",
  SHARED_MAPPING_FAILED: "共享映射未通过",
  SHARED_UNMAPPED_FAILED: "解除共享映射未通过",
  SHARED_CHILD_OBSERVATION_FAILED: "父子进程共享结果未通过",
  STDERR_DIAGNOSTIC: "运行诊断",
};

const reasons = {
  missing_config: "模型未配置",
  feedback_unavailable: "追加提示失败，已保留判分",
  not_requested: "本次无需调用模型",
  timeout: "模型响应超时",
  provider_http_error: "模型服务返回错误",
  provider_unavailable: "模型服务暂不可用",
  invalid_response: "模型响应格式未通过校验",
  invalid_text: "模型提示文本未通过校验",
  mapping_concept: "模型对进程地址空间的说明未通过校验",
  answer_disclosure: "模型提示包含解答",
  invalid_evidence: "模型引用的证据未通过校验",
};

export function diagnosticLabel(tag) {
  return labels[tag] || tag;
}

export function feedbackSource(hints) {
  if (hints.source?.startsWith("llm:")) return "AI 模型 " + hints.source.slice(4);
  if (hints.source !== "rule_fallback") return "";
  const reason = reasons[hints.ai_fallback_reason];
  return reason ? "本地规则 · " + reason : "本地规则";
}
