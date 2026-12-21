using UnrealBuildTool;
using System.Collections.Generic;

public class MoonAnchorSampleEditorTarget : TargetRules
{
    public MoonAnchorSampleEditorTarget(TargetInfo Target) : base(Target)
    {
        Type = TargetType.Editor;
        DefaultBuildSettings = BuildSettingsVersion.Latest;
        ExtraModuleNames.Add("MoonAnchorSample");
    }
}
