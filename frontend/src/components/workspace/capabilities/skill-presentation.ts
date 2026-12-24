import {
  BookOpenIcon,
  ChartNoAxesCombinedIcon,
  CodeIcon,
  FileSearchIcon,
  ImageIcon,
  MicIcon,
  PresentationIcon,
  SearchIcon,
  ShieldCheckIcon,
  SparklesIcon,
  type LucideIcon,
} from "lucide-react";

import type { Skill } from "@/core/skills/type";

// 被解析出卡片摘要，不是运行时技能描述的拷贝。
// 保持按键与技能/公用一致。目录合同测试检查此功能。
export const builtinSkillPresentation: Readonly<
  Record<string, { title: string; description: string; icon: LucideIcon }>
> = {
  "deep-research": {
    title: "深度研究",
    description: "围绕复杂问题检索、交叉验证资料，整理成有据可查的研究报告。",
    icon: SearchIcon,
  },
  "data-analysis": {
    title: "数据分析",
    description: "分析表格与结构化数据，发现规律，并用图表清晰呈现结论。",
    icon: ChartNoAxesCombinedIcon,
  },
  "academic-paper-review": {
    title: "学术论文审阅",
    description: "梳理论文的方法、贡献与不足，生成结构化评审和改进建议。",
    icon: BookOpenIcon,
  },
  "ppt-generation": {
    title: "演示文稿",
    description: "将想法与资料组织成完整的演示文稿，让内容更清晰、更易表达。",
    icon: PresentationIcon,
  },
  "frontend-design": {
    title: "前端设计",
    description: "设计并实现网页与交互界面，兼顾视觉表达和实际使用体验。",
    icon: CodeIcon,
  },
  "image-generation": {
    title: "图像创作",
    description: "根据描述生成图片，把构思变成可直接查看和使用的视觉素材。",
    icon: ImageIcon,
  },
  "podcast-generation": {
    title: "播客制作",
    description: "将资料和主题整理成播客内容，完成从脚本到音频的创作。",
    icon: MicIcon,
  },
  "skill-creator": {
    title: "技能创建",
    description: "把你的工作方法整理成可复用技能，帮助 Agent 掌握新的任务。",
    icon: SparklesIcon,
  },
  "skill-reviewer": {
    title: "技能审阅",
    description: "检查技能包的质量与潜在问题，给出可执行的改进建议。",
    icon: ShieldCheckIcon,
  },
  "systematic-literature-review": {
    title: "系统文献综述",
    description: "系统检索和整理研究文献，梳理主题、证据与尚待解决的问题。",
    icon: FileSearchIcon,
  },
  bootstrap: {
    title: "首次使用引导",
    description:
      "通过对话了解工作目标、表达偏好和协作方式，生成个性化的 SOUL.md 文件。",
    icon: SparklesIcon,
  },
  "chart-visualization": {
    title: "统计图表",
    description:
      "根据汇总数据选择柱状图、折线图或饼图，核对标签、数值和单位后呈现结果。",
    icon: ChartNoAxesCombinedIcon,
  },
  "claude-to-sinopharm": {
    title: "平台接口协作",
    description:
      "通过 SinopharmClaw 的 HTTP 接口处理会话、提交任务并查看执行结果。",
    icon: SparklesIcon,
  },
  "code-documentation": {
    title: "代码文档",
    description: "阅读项目代码，编写接口说明、架构文档和开发使用指南。",
    icon: SparklesIcon,
  },
  "consulting-analysis": {
    title: "咨询分析",
    description: "拆解业务问题、比较可行方案并形成有依据的咨询分析报告。",
    icon: SparklesIcon,
  },
  "find-skills": {
    title: "查找技能",
    description: "按需要完成的任务检索可用技能，比较适用范围并提供安装指引。",
    icon: SparklesIcon,
  },
  "github-deep-research": {
    title: "代码仓库研究",
    description: "对 GitHub 仓库开展多轮研究，梳理架构、重要实现和项目演变。",
    icon: SparklesIcon,
  },
  "music-generation": {
    title: "音乐创作",
    description: "根据主题、风格和情绪要求创作歌曲或纯音乐。",
    icon: SparklesIcon,
  },
  "newsletter-generation": {
    title: "简报制作",
    description: "围绕指定主题筛选信息、提炼要点，整理成适合定期阅读的简报。",
    icon: SparklesIcon,
  },
  "payroll-report": {
    title: "薪酬统计报告",
    description:
      "汇总授权公司与部门的月薪和年终奖，核对个人五险二金、个税、应发及实发。",
    icon: ChartNoAxesCombinedIcon,
  },
  "surprise-me": {
    title: "创意惊喜",
    description: "根据对话中的兴趣和偏好，设计新颖、有趣的个性化作品。",
    icon: SparklesIcon,
  },
  "vercel-deploy": {
    title: "网站部署",
    description: "把网站或应用部署到 Vercel，查看预览地址和发布状态。",
    icon: SparklesIcon,
  },
  "video-generation": {
    title: "视频生成",
    description: "根据文字或参考素材制作视频，组织镜头、动作与画面风格。",
    icon: SparklesIcon,
  },
  "web-design-guidelines": {
    title: "网页规范检查",
    description:
      "按网页设计规范检查界面的一致性、易用性和无障碍支持，并给出修正建议。",
    icon: SparklesIcon,
  },
};

// 展示名只用于界面和搜索，绑定、权限校验、会话引用始终使用技能标识。
export function skillTitle(
  name: string,
  locale: string,
  category?: string | null,
) {
  if (locale !== "zh-CN") return name;
  if (
    name === "hr-organization-personnel-report-v3" &&
    (!category || category === "custom")
  )
    return "人力资源报告 V3";
  if (
    (!category || category === "public") &&
    Object.hasOwn(builtinSkillPresentation, name)
  )
    return builtinSkillPresentation[name]?.title ?? name;
  return name;
}

export function presentSkill(skill: Skill, locale: string) {
  const presentation =
    skill.category === "public" &&
    Object.hasOwn(builtinSkillPresentation, skill.name)
      ? builtinSkillPresentation[skill.name]
      : undefined;
  return {
    title: skillTitle(skill.name, locale, skill.category),
    description:
      locale === "zh-CN" && presentation
        ? presentation.description
        : skill.description,
    icon: presentation?.icon,
  };
}
