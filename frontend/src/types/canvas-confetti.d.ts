/** 仅声明本项目使用的粒子效果参数，防止错误字段或类型传入动画库。 */
declare module "canvas-confetti" {
  export default function confetti(options: {
    particleCount?: number;
    startVelocity?: number;
    angle?: number;
    spread?: number;
    origin: { x: number; y: number };
  }): Promise<null> | null;
}
