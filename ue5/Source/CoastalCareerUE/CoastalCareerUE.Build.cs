using UnrealBuildTool;

public class CoastalCareerUE : ModuleRules
{
    public CoastalCareerUE(ReadOnlyTargetRules Target) : base(Target)
    {
        PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;
        PublicDependencyModuleNames.AddRange(new[]
        {
            "Core",
            "CoreUObject",
            "Engine",
            "RHI",
            "RenderCore",
            "InputCore",
            "Sockets",
            "Networking",
            "Slate",
            "SlateCore",
            "Json",
            "JsonUtilities",
        });
    }
}
