using UnrealBuildTool;
using System.Collections.Generic;

public class MoonAnchorSampleTarget : TargetRules
{
    public MoonAnchorSampleTarget(TargetInfo Target) : base(Target)
    {
        Type = TargetType.Game;
        DefaultBuildSettings = BuildSettingsVersion.Latest;
        ExtraModuleNames.Add("MoonAnchorSample");
    }
}
