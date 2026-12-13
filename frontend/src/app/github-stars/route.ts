// 旧客户端仍可能请求此路径，停用后不再访问外部服务。
export function GET() {
  return new Response(null, { status: 410 });
}
