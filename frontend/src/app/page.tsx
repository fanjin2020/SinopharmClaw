import { Header } from "@/components/landing/header";
import { Hero } from "@/components/landing/hero";

export default function LandingPage() {
  return (
    <div className="min-h-dvh overflow-x-clip bg-[#08192d] text-white">
      <Header locale="zh-CN" className="text-white" />
      <Hero />
    </div>
  );
}
