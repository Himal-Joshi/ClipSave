import {
  Camera,
  Film,
  Globe,
  MessageSquare,
  Play,
  Share2,
  Bookmark,
  Briefcase,
} from "lucide-react";
import type { PlatformMatch } from "@/lib/platform";

export function PlatformBadge({ platform }: { platform: PlatformMatch }) {
  const iconProps = { className: "h-4 w-4 shrink-0", "aria-hidden": true as const };

  const renderIcon = () => {
    switch (platform.id) {
      case "youtube":
        return <Play {...iconProps} />;
      case "tiktok":
        return <Film {...iconProps} />;
      case "instagram":
        return <Camera {...iconProps} />;
      case "facebook":
        return <Share2 {...iconProps} />;
      case "x":
        return <MessageSquare {...iconProps} />;
      case "reddit":
        return <MessageSquare {...iconProps} />;
      case "linkedin":
        return <Briefcase {...iconProps} />;
      case "pinterest":
        return <Bookmark {...iconProps} />;
      default:
        return <Globe {...iconProps} />;
    }
  };

  return (
    <span
      data-testid="platform-badge"
      className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium ${platform.accentClass}`}
    >
      {renderIcon()}
      <span>{platform.label}</span>
    </span>
  );
}
