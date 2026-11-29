// 错误统一响应
export interface ApiErrorResponse {
  /** 错误详情 */
  error: {
    /** 错误代码 */
    code: string;
    /** 错误消息 */
    message: string;
    /** 错误详情 */
    details?: string;
    /** 字段验证错误 */
    fieldErrors?: Record<string, string[]>;
    /** 未知异常（500）的错误编号：服务端日志里同一个编号那行有调用栈和原因，前端只拿到编号和一句说明（T86 体检 #27c） */
    errorId?: string;
    /** 错误发生时间 */
    timestamp?: number;
  };
}

