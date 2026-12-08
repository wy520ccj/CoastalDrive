#include "CareerBridgeGameMode.h"

#include "Camera/CameraActor.h"
#include "Camera/CameraComponent.h"
#include "Camera/PlayerCameraManager.h"
#include "CoastalAtelierAssets.h"
#include "CoastalAtelierUI.h"
#include "Components/DirectionalLightComponent.h"
#include "Components/ExponentialHeightFogComponent.h"
#include "Components/HierarchicalInstancedStaticMeshComponent.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "Components/PointLightComponent.h"
#include "Components/SceneCaptureComponent2D.h"
#include "Components/SceneComponent.h"
#include "Components/SkyAtmosphereComponent.h"
#include "Components/SkyLightComponent.h"
#include "Components/SpotLightComponent.h"
#include "Components/StaticMeshComponent.h"
#include "Components/VolumetricCloudComponent.h"
#include "DynamicRHI.h"
#include "Dom/JsonObject.h"
#include "Framework/Application/SlateApplication.h"
#include "Engine/AssetManager.h"
#include "Engine/DirectionalLight.h"
#include "Engine/Engine.h"
#include "Engine/ExponentialHeightFog.h"
#include "Engine/GameViewportClient.h"
#include "Engine/PostProcessVolume.h"
#include "Engine/SkyLight.h"
#include "Engine/StaticMesh.h"
#include "Engine/StaticMeshActor.h"
#include "Engine/StreamableManager.h"
#include "Engine/TextureRenderTarget2D.h"
#include "EngineUtils.h"
#include "ImageUtils.h"
#include "GameFramework/GameUserSettings.h"
#include "GameFramework/PlayerController.h"
#include "HAL/FileManager.h"
#include "HAL/PlatformProcess.h"
#include "InputCoreTypes.h"
#include "Kismet/GameplayStatics.h"
#include "LocalVertexFactory.h"
#include "Materials/Material.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Materials/MaterialInterface.h"
#include "Materials/MaterialParameterCollection.h"
#include "Materials/MaterialParameterCollectionInstance.h"
#include "Misc/CommandLine.h"
#include "Misc/ConfigCacheIni.h"
#include "Misc/DelayedAutoRegister.h"
#include "Misc/EngineVersion.h"
#include "Misc/FileHelper.h"
#include "Misc/PackageName.h"
#include "Misc/Parse.h"
#include "Misc/Paths.h"
#include "Modules/ModuleManager.h"
#include "PipelineStateCache.h"
#include "PSOPrecache.h"
#include "RenderingThread.h"
#include "RenderTimer.h"
#include "RHICommandList.h"
#include "RHIStrings.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "ShaderPipelineCache.h"
#include "Slate/SceneViewport.h"
#include "SocketSubsystem.h"
#include "Sockets.h"
#include "TimerManager.h"
#include "UObject/ConstructorHelpers.h"
#include "UnrealClient.h"
#include "UnrealEngine.h"
#include "Widgets/SWindow.h"

#include <atomic>

#if PLATFORM_WINDOWS
#include "Windows/AllowWindowsPlatformTypes.h"
#include <windows.h>
#include "Windows/HideWindowsPlatformTypes.h"
#endif

namespace
{
    constexpr int32 ScreenPcts[] = { 75, 85, 100 };
    const FIntPoint DisplayResolutions[] = {{1280, 720}, {1600, 900}, {1920, 1080}, {2560, 1440}, {2560, 1600}};
    constexpr double PoseBufferDelaySec = 0.026;
    constexpr double PoseExtrapolationSec = 0.035;
    constexpr int32 ShaderCacheSchemaVersion = 1;
    constexpr double ShaderPrewarmLimitSec = 90.0;
    constexpr TCHAR ShaderPrewarmManifest[] = TEXT("Data/shader_prewarm_manifest.json");
    constexpr TCHAR AtmosphereMaterialPath[] = TEXT("/Game/CoastSprint/Materials/M_PP_CoastalAtmosphere.M_PP_CoastalAtmosphere");
    constexpr TCHAR LampMaterialPath[] = TEXT("/Game/CoastSprint/Vehicles/Materials/M_Veh_DynLamp.M_Veh_DynLamp");
    constexpr TCHAR LensMaterialPath[] = TEXT("/Game/CoastSprint/Vehicles/Materials/M_Veh_DynLens.M_Veh_DynLens");
    constexpr TCHAR CockpitShellPath[] = TEXT("/Game/CoastSprint/Vehicles/Cockpit/SM_Cockpit_Shell.SM_Cockpit_Shell");
    constexpr TCHAR CockpitWheelPath[] = TEXT("/Game/CoastSprint/Vehicles/Cockpit/SM_Cockpit_SteeringWheel.SM_Cockpit_SteeringWheel");
    constexpr TCHAR CockpitNeedlePath[] = TEXT("/Game/CoastSprint/Vehicles/Cockpit/SM_Cockpit_Needle.SM_Cockpit_Needle");

    struct FCockpitViewProfile
    {
        const TCHAR* DesignId;
        double CockpitOffsetZCm; // 整套 3D 驾驶舱随车型离地高度的垂直偏移（cm）
        FVector LocalEyeCm;      // 相对 CockpitRoot 的主驾眼点（cm）
        double PitchDeg;         // 默认微下俯角（度）
    };

    const FCockpitViewProfile& ResolveCockpitViewProfile(const FString& DesignId)
    {
        // 8 款车库车型按真实车高与坐姿风格梯度分级（总眼高 = CockpitOffsetZCm + LocalEyeCm.Z）：
        // 远航 GT 117.5 / Lotus Elise 118.5 / 911 Turbo 125.0 / GR86 126.0 / BRZ 127.0 / BMW 1M 134.0 / i20 137.0 / WRX STI 142.0 cm
        static const FCockpitViewProfile Profiles[] = {
            { TEXT("coastal-gt"),            -3.0, FVector(-19.5, -34.0, 120.5), -5.2 },
            { TEXT("coastal-roadster"),      -2.0, FVector(-19.5, -34.0, 120.5), -5.3 },
            { TEXT("porsche-930"),           +3.5, FVector(-20.0, -34.0, 121.5), -5.5 },
            { TEXT("gr86-2022-premium-6mt"), +4.5, FVector(-20.0, -34.0, 121.5), -5.5 },
            { TEXT("game-tuned"),            +5.5, FVector(-20.0, -34.0, 121.5), -5.5 },
            { TEXT("club-coupe"),           +12.0, FVector(-20.0, -34.0, 122.0), -5.7 },
            { TEXT("coastal-hatch"),        +15.0, FVector(-20.0, -34.0, 122.0), -5.8 },
            { TEXT("subaru-wrx-sti"),       +20.0, FVector(-20.0, -34.0, 122.0), -6.0 },
        };
        for (const FCockpitViewProfile& Profile : Profiles)
        {
            if (DesignId.Equals(Profile.DesignId, ESearchCase::IgnoreCase))
            {
                return Profile;
            }
        }
        return Profiles[3]; // 未知/扩展工程车回退至 GR86 标准跑车坐姿（125.5 cm）
    }

    bool bSessionShadersWarmed = false;
    bool bSessionShaderPrewarmAttempted = false;
    bool bBundledShaderCacheBatch = false;
    std::atomic<uint32> SessionBundledCompiled{0};
    FDelegateHandle ShaderCacheOpenedHandle;
    FDelegateHandle ShaderCacheCompletedHandle;

    void TrackShaderFileCache()
    {
        if (ShaderCacheOpenedHandle.IsValid())
        {
            return;
        }
        ShaderCacheOpenedHandle = FShaderPipelineCache::GetCacheOpenedDelegate().AddLambda(
            [](const FString& Key, EShaderPlatform, uint32, const FGuid&,
                FShaderPipelineCache::FShaderCachePrecompileContext& Context)
            {
                // UE 5.8 的内置缓存 Key 等于缓存名，本地用户缓存的 Key 另带 _usr。
                bBundledShaderCacheBatch = Key == Context.GetCacheName();
            });
        ShaderCacheCompletedHandle = FShaderPipelineCache::GetPrecompilationCompleteDelegate().AddLambda(
            [](uint32 Count, double, const FShaderPipelineCache::FShaderCachePrecompileContext&)
            {
                if (bBundledShaderCacheBatch)
                {
                    SessionBundledCompiled.fetch_add(Count, std::memory_order_relaxed);
                }
            });
    }

    void LogShaderStartup(const FString& Message)
    {
        UE_LOG(LogTemp, Display, TEXT("%s"), *Message);
#if NO_LOGGING
        // Shipping 的引擎日志可以在编译期关闭，保留自动化所需的启动结果。
        const FString LogFile = FPaths::ProjectLogDir() / TEXT("ShaderPrewarm.log");
        IFileManager::Get().MakeDirectory(*FPaths::ProjectLogDir(), true);
        FFileHelper::SaveStringToFile(Message + LINE_TERMINATOR, *LogFile,
            FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM, &IFileManager::Get(), FILEWRITE_Append);
#endif
    }

    FString ShaderCacheStatePath()
    {
        return FPaths::ProjectSavedDir() / TEXT("ShaderCacheState.json");
    }

    FString ShaderPipelineCachePath(bool bBundled)
    {
        constexpr TCHAR Section[] = TEXT("ShaderPipelineCache.CacheFile");
        const TCHAR* Key = bBundled ? TEXT("CacheFileNameOverride") : TEXT("UserCacheFileNameOverride");
        FString Name;
        if (!(GConfig->GetString(Section, Key, Name, GGameUserSettingsIni)
            || GConfig->GetString(Section, Key, Name, GGameIni)) || Name.IsEmpty())
        {
            Name = FApp::GetProjectName();
        }
        const FString BaseName = FString::Printf(TEXT("%s_%s"), *Name,
            *LegacyShaderPlatformToShaderFormat(GMaxRHIShaderPlatform).ToString());
        if (bBundled)
        {
            return FPaths::ProjectContentDir() / TEXT("PipelineCaches")
                / ANSI_TO_TCHAR(FPlatformProperties::IniPlatformName()) / (BaseName + TEXT(".stable.upipelinecache"));
        }
        return FPaths::ProjectSavedDir() / (BaseName + TEXT(".upipelinecache"));
    }

    bool HasPersistedShaderPipeline()
    {
        IFileManager& Files = IFileManager::Get();
        // 若内置缓存已涵盖所有请求，增量保存可以成功而不创建用户文件。
        return Files.FileSize(*ShaderPipelineCachePath(false)) > 0
            || Files.FileSize(*ShaderPipelineCachePath(true)) > 0;
    }

    TSharedPtr<FJsonObject> ReadShaderJson(const FString& Path)
    {
        FString Contents;
        TSharedPtr<FJsonObject> Result;
        if (FFileHelper::LoadFileToString(Contents, *Path))
        {
            FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Contents), Result);
        }
        return Result;
    }

    void PauseShaderFileCache()
    {
        if (!FShaderPipelineCache::IsBatchingPaused())
        {
            FShaderPipelineCache::PauseBatching();
        }
    }

    enum ELampMaterial { TailDim, TailBright, AmberSignal, CoolHead, ReverseWhite, LensDim, LensBright, LensAmber };
    enum ELampState : uint8 { LampsVisible = 1, LampsBrake = 2, LampsReverse = 4, LampsLeft = 8, LampsRight = 16 };

    const FLinearColor TrafficPaintColors[] = {
        FLinearColor(0.82f, 0.85f, 0.90f, 1.0f),
        FLinearColor(0.05f, 0.22f, 0.58f, 1.0f),
        FLinearColor(0.76f, 0.07f, 0.06f, 1.0f),
        FLinearColor(0.10f, 0.12f, 0.15f, 1.0f),
        FLinearColor(0.86f, 0.56f, 0.06f, 1.0f),
        FLinearColor(0.08f, 0.34f, 0.19f, 1.0f),
    };

    struct FCoastalGraphicsPreset
    {
        int32 Cascades;
        int32 ShadowResolution;
        float ShadowDistance;
        float ShadowDistanceScale;
        float ShadowRadiusThreshold;
        float SsrPostProcessQuality;
        int32 CloudSamples;
        float NanitePixelsPerEdge;
        int32 Anisotropy;
        int32 SsrHalfRes;
    };

    constexpr FCoastalGraphicsPreset GraphicsPresets[] = {
        { 2, 1024, 16000.0f, 0.85f, 0.035f, 20.0f,  48, 1.45f,  8, 1 },
        { 3, 1536, 22000.0f, 1.00f, 0.025f, 48.0f,  64, 1.15f, 16, 1 },
        { 4, 2048, 36000.0f, 1.30f, 0.012f, 80.0f,  96, 0.75f, 16, 0 },
    };

    FVector LimitPoseTangent(const FVector& Tangent, const FVector& Displacement)
    {
        // 每轴切线与段位移同向，两端斜率之和至多为割线斜率的三倍。
        const FVector Limit = Displacement * 1.5;
        return FVector(
            FMath::Clamp(Tangent.X, FMath::Min(0.0, Limit.X), FMath::Max(0.0, Limit.X)),
            FMath::Clamp(Tangent.Y, FMath::Min(0.0, Limit.Y), FMath::Max(0.0, Limit.Y)),
            FMath::Clamp(Tangent.Z, FMath::Min(0.0, Limit.Z), FMath::Max(0.0, Limit.Z)));
    }

    template <typename T>
    void SetCoastalCVar(const TCHAR* Name, T Value)
    {
        if (IConsoleVariable* Var = IConsoleManager::Get().FindConsoleVariable(Name))
        {
            Var->Set(Value, ECVF_SetByCode);
        }
    }

    double ReadSimCpuSeconds(void* ProcessHandle)
    {
#if PLATFORM_WINDOWS
        FILETIME Created, Exited, Kernel, User;
        if (ProcessHandle && ::GetProcessTimes(static_cast<HANDLE>(ProcessHandle), &Created, &Exited, &Kernel, &User))
        {
            const uint64 KernelTicks = (uint64(Kernel.dwHighDateTime) << 32) | Kernel.dwLowDateTime;
            const uint64 UserTicks = (uint64(User.dwHighDateTime) << 32) | User.dwLowDateTime;
            return double(KernelTicks + UserTicks) * 1.0e-7;
        }
#endif
        return -1.0;
    }

    void ApplyCoastalRuntimeCVars()
    {
        SetCoastalCVar(TEXT("r.GenerateMeshDistanceFields"), 0);
        SetCoastalCVar(TEXT("r.RDG.AsyncCompute"), 0);
        SetCoastalCVar(TEXT("r.TSR.AsyncCompute"), 0);
        SetCoastalCVar(TEXT("r.HZBOcclusion"), 0);
        SetCoastalCVar(TEXT("r.TSR.History.ScreenPercentage"), 100);
        SetCoastalCVar(TEXT("r.MaxAnisotropy"), 16);
        SetCoastalCVar(TEXT("r.CreateShadersOnLoad"), 1);
        SetCoastalCVar(TEXT("r.Shadow.CacheWholeSceneShadows"), 1);
        SetCoastalCVar(TEXT("r.Shadow.CSM.TransitionScale"), 1.0f);
        SetCoastalCVar(TEXT("gc.AllowParallelGC"), 1);
        SetCoastalCVar(TEXT("gc.IncrementalBeginDestroyEnabled"), 1);
        SetCoastalCVar(TEXT("gc.TimeBetweenPurgingPendingKillObjects"), 120.0f);
        SetCoastalCVar(TEXT("FX.BatchAsync"), 1);
        SetCoastalCVar(TEXT("r.SSR.Temporal"), 1);
        SetCoastalCVar(TEXT("r.VolumetricCloud"), 1);
        SetCoastalCVar(TEXT("r.VolumetricCloud.Shadow.ViewRaySampleMaxCount"), 6);
        SetCoastalCVar(TEXT("r.VolumetricCloud.ReflectionRaySampleMaxCount"), 6);
        SetCoastalCVar(TEXT("r.VolumetricCloud.SkyAO"), 0);
        SetCoastalCVar(TEXT("r.VolumetricCloud.EnableAerialPerspectiveSampling"), 1);
        SetCoastalCVar(TEXT("r.VolumetricCloud.StepSizeOnZeroConservativeDensity"), 2);
        SetCoastalCVar(TEXT("r.AmbientOcclusion.Compute"), 0);
        SetCoastalCVar(TEXT("r.SkyLight.RealTimeReflectionCapture.TimeSlice"), 1);
        SetCoastalCVar(TEXT("r.Streaming.FullyLoadUsedTextures"), 1);
        SetCoastalCVar(TEXT("r.Streaming.PoolSize"), 3072);
        SetCoastalCVar(TEXT("r.Streaming.LimitPoolSizeToVRAM"), 1);
        SetCoastalCVar(TEXT("r.Streaming.Boost"), 2.0f);
        SetCoastalCVar(TEXT("r.SkeletalMeshLODBias"), 0);
        SetCoastalCVar(TEXT("foliage.DensityScale"), 1.0f);
        SetCoastalCVar(TEXT("grass.DensityScale"), 1.0f);
        SetCoastalCVar(TEXT("r.Tonemapper.Sharpen"), 0.35f);
    }

#if UE_BUILD_SHIPPING && IS_MONOLITHIC
    // The packaged INI can predate the EXE. Set startup-only CVars before RHI and shader cache initialization.
    FDelayedAutoRegisterHelper CoastalPreRHISettings(EDelayedRegisterRunPhase::PreRHIInit, []()
    {
        ApplyCoastalRuntimeCVars();
        SetCoastalCVar(TEXT("r.Lumen.DiffuseIndirect.Allow"), 0);
        SetCoastalCVar(TEXT("D3D12.PSO.DriverOptimizedDiskCache"), 1);
        SetCoastalCVar(TEXT("D3D12.PSO.DiskCache"), 1);
        SetCoastalCVar(TEXT("r.PSOPrecaching"), 1);
        SetCoastalCVar(TEXT("r.PSOPrecache.GlobalShaders"), 1);
        SetCoastalCVar(TEXT("r.PSOPrecache.ProxyCreationDelayStrategy"), 0);
        SetCoastalCVar(TEXT("r.ShaderPipelineCache.Enabled"), 1);
        SetCoastalCVar(TEXT("r.ShaderPipelineCache.StartupMode"), 3);
        SetCoastalCVar(TEXT("r.ShaderPipelineCache.AutoSaveTime"), 10);
        SetCoastalCVar(TEXT("r.ShaderPipelineCache.BatchSize"), 64);
        SetCoastalCVar(TEXT("r.ShaderPipelineCache.BatchTime"), 16.0f);
        SetCoastalCVar(TEXT("r.ShaderPipelineCache.SaveUserCache"), 1);
        SetCoastalCVar(TEXT("r.ShaderPipelineCache.LogPSO"), 1);
        TrackShaderFileCache();
    });
#endif

    constexpr int32 LEGACY_PY_PORT = 28460;
    constexpr int32 LEGACY_UE_PORT = 28461;
    constexpr double CELL_LENGTH_M = 1000.0;
    constexpr double MORNING_TILE_ADVANCE_M = 1000.0;
    constexpr double AMBER_TILE_ADVANCE_M = 989.9585640718633;

    uint64 Mix64(uint64 Value)
    {
        Value ^= Value >> 30;
        Value *= 0xBF58476D1CE4E5B9ULL;
        Value ^= Value >> 27;
        Value *= 0x94D049BB133111EBULL;
        return Value ^ (Value >> 31);
    }

    void HighwayCurveSigns(int64 Seed, int64 CellIndex, int32& OutSide, int32& OutHill)
    {
        const uint64 Bits = Mix64(static_cast<uint64>(Seed) ^ Mix64(static_cast<uint64>(CellIndex)));
        OutSide = (Bits & 1ULL) ? -1 : 1;
        OutHill = (Bits & 2ULL) ? -1 : 1;
    }

    int32 AmberTileTypeIndex(int32 Side, int32 Hill)
    {
        // 0=LU (side=-1,hill=+1), 1=LD (side=-1,hill=-1), 2=RU (side=+1,hill=+1), 3=RD (side=+1,hill=-1)
        return ((Side < 0) ? 0 : 2) + ((Hill > 0) ? 0 : 1);
    }

    double HighwayBump(double T)
    {
        const double U = 1.0 - T;
        return 64.0 * T * T * T * U * U * U;
    }

    double HighwaySlope(double T)
    {
        const double U = 1.0 - T;
        return 192.0 * T * T * U * U * (1.0 - 2.0 * T) / CELL_LENGTH_M;
    }

    FVector CdToUeLocation(double Xm, double Ym, double Zm)
    {
        return FVector(Ym * 100.0, Xm * 100.0, Zm * 100.0);
    }

    double CdHeadingToUeYaw(double HeadingDeg)
    {
        return -HeadingDeg;
    }

    int32 WrapIndex(int32 Value, int32 Delta, int32 Count)
    {
        return ((Value + Delta) % Count + Count) % Count;
    }

    FString NormalizeLevelShortName(const FString& Raw)
    {
        FString Name = Raw;
        int32 SlashIdx = INDEX_NONE;
        if (Name.FindLastChar(TEXT('/'), SlashIdx))
        {
            Name = Name.Mid(SlashIdx + 1);
        }
        int32 DotIdx = INDEX_NONE;
        if (Name.FindChar(TEXT('.'), DotIdx))
        {
            Name = Name.Left(DotIdx);
        }
        if (Name.StartsWith(TEXT("UEDPIE_")))
        {
            const int32 FirstUnderscore = Name.Find(TEXT("_"));
            if (FirstUnderscore != INDEX_NONE)
            {
                const int32 SecondUnderscore = Name.Find(TEXT("_"), ESearchCase::IgnoreCase, ESearchDir::FromStart, FirstUnderscore + 1);
                if (SecondUnderscore != INDEX_NONE)
                {
                    Name = Name.Mid(SecondUnderscore + 1);
                }
            }
        }
        return Name;
    }

    bool ParseScreenToken(const FString& Raw, EAtelierScreen& OutScreen)
    {
        const FString Low = Raw.ToLower();
        if (Low == TEXT("home")) { OutScreen = EAtelierScreen::Home; return true; }
        if (Low == TEXT("board") || Low == TEXT("careerboard")) { OutScreen = EAtelierScreen::CareerBoard; return true; }
        if (Low == TEXT("brief") || Low == TEXT("careerbrief")) { OutScreen = EAtelierScreen::CareerBrief; return true; }
        if (Low == TEXT("garage")) { OutScreen = EAtelierScreen::Garage; return true; }
        if (Low == TEXT("settings")) { OutScreen = EAtelierScreen::Settings; return true; }
        if (Low == TEXT("maps") || Low == TEXT("mapselect")) { OutScreen = EAtelierScreen::MapSelect; return true; }
        if (Low == TEXT("endless") || Low == TEXT("endlesshighway") || Low == TEXT("highway")) { OutScreen = EAtelierScreen::EndlessHighway; return true; }
        if (Low == TEXT("aitraining")) { OutScreen = EAtelierScreen::AiTraining; return true; }
        return false;
    }

    // 分赛道清新鲜丽电影调色、高光比冷暖分离、近清远蓝空气透视与晴雨分治路面配方（仅作用于表现层）
    struct FMapAtmosphereProfile
    {
        float ExposureBias = 1.24f;
        float SunIntensityScale = 0.98f;
        float SunMinTemperatureK = 0.0f;
        float SkyAtmoLumScale = 1.0f;
        float SkyAtmoMieScale = 1.0f;
        float FogDesaturate = 0.0f;
        FVector4 Saturation = FVector4(1.10, 1.12, 1.16, 1.0);
        FVector4 Contrast = FVector4(1.04, 1.04, 1.04, 1.0);
        FVector4 Gamma = FVector4(1.000, 1.005, 1.015, 1.0);
        FVector4 Gain = FVector4(1.000, 1.000, 1.000, 1.0);
        FVector4 Offset = FVector4(0.0, 0.0, 0.0, 0.0);
        float BloomIntensity = 0.12f;
        float BloomThreshold = 2.40f;
        float VignetteIntensity = 0.10f;
        float SkyLiftScale = 1.16f;
        float SkyColorNeutralize = 0.0f;
        FLinearColor MinLowerHemiColor = FLinearColor(0.08f, 0.10f, 0.12f, 1.0f);
        float FogDensityScale = 0.72f;
        float FogMaxOpacityBoost = 0.00f;
        float FogMinStartDistCm = 14000.0f;
        float RoadWetness = 0.06f;
        float SunGlowBase = 0.032f;
        FLinearColor SunGlowColor = FLinearColor(1.0f, 0.92f, 0.78f, 1.0f);
        FLinearColor PuddleSkyTint = FLinearColor(0.32f, 0.64f, 0.94f, 1.0f);
    };

    FMapAtmosphereProfile GetMapAtmosphereProfile(const FString& MapId)
    {
        FMapAtmosphereProfile P;
        if (MapId == TEXT("coastal-corridor") || MapId == TEXT("four-seasons")
            || MapId == TEXT("mountain-touge") || MapId == TEXT("metro-interchange"))
        {
            P.ExposureBias = 1.28f;
            P.SunIntensityScale = 1.00f;
            P.Saturation = FVector4(1.09, 1.11, 1.15, 1.0);
            P.Contrast = FVector4(1.05, 1.05, 1.05, 1.0);
            P.Gamma = FVector4(1.000, 1.005, 1.015, 1.0);
            P.Gain = FVector4(1.000, 1.000, 1.000, 1.0);
            P.Offset = FVector4(0.0, 0.0, 0.0, 0.0);
            P.BloomIntensity = 0.14f;
            P.BloomThreshold = 2.25f;
            P.VignetteIntensity = 0.10f;
            P.SkyLiftScale = 1.14f;
            P.SkyColorNeutralize = 0.0f;
            P.MinLowerHemiColor = FLinearColor(0.09f, 0.10f, 0.13f, 1.0f);
            P.FogDensityScale = 0.80f;
            P.FogMaxOpacityBoost = 0.00f;
            P.FogMinStartDistCm = 14000.0f;
            P.RoadWetness = 0.06f;
            P.SunGlowBase = 0.036f;
            P.SunGlowColor = FLinearColor(1.0f, 0.90f, 0.72f, 1.0f);
            P.PuddleSkyTint = FLinearColor(0.36f, 0.66f, 0.94f, 1.0f);
        }
        else if (MapId == TEXT("expressway-amber"))
        {
            P.ExposureBias = 1.44f;
            P.SunIntensityScale = 0.96f;
            P.SunMinTemperatureK = 4250.0f;
            P.SkyAtmoLumScale = 1.0f;
            P.SkyAtmoMieScale = 0.88f;
            P.FogDesaturate = 0.0f;
            P.Saturation = FVector4(1.06, 1.08, 1.14, 1.0);
            P.Contrast = FVector4(1.05, 1.05, 1.05, 1.0);
            P.Gamma = FVector4(1.005, 1.010, 1.022, 1.0);
            P.Gain = FVector4(1.000, 1.000, 1.000, 1.0);
            P.Offset = FVector4(0.0, 0.0, 0.0, 0.0);
            P.BloomIntensity = 0.13f;
            P.BloomThreshold = 2.45f;
            P.VignetteIntensity = 0.10f;
            P.SkyLiftScale = 1.48f;
            P.SkyColorNeutralize = 0.0f;
            P.MinLowerHemiColor = FLinearColor(0.10f, 0.09f, 0.12f, 1.0f);
            P.FogDensityScale = 0.72f;
            P.FogMaxOpacityBoost = 0.00f;
            P.FogMinStartDistCm = 13500.0f;
            P.RoadWetness = 0.30f;
            P.SunGlowBase = 0.034f;
            P.SunGlowColor = FLinearColor(1.0f, 0.78f, 0.46f, 1.0f);
            P.PuddleSkyTint = FLinearColor(0.88f, 0.64f, 0.42f, 1.0f);
        }
        else if (MapId == TEXT("expressway-morning"))
        {
            P.ExposureBias = 1.32f;
            P.SunIntensityScale = 0.98f;
            P.Saturation = FVector4(1.10, 1.12, 1.16, 1.0);
            P.Contrast = FVector4(1.04, 1.04, 1.04, 1.0);
            P.Gamma = FVector4(1.000, 1.005, 1.015, 1.0);
            P.Gain = FVector4(1.000, 1.000, 1.000, 1.0);
            P.Offset = FVector4(0.0, 0.0, 0.0, 0.0);
            P.BloomIntensity = 0.12f;
            P.BloomThreshold = 2.40f;
            P.VignetteIntensity = 0.10f;
            P.SkyLiftScale = 1.20f;
            P.SkyColorNeutralize = 0.0f;
            P.MinLowerHemiColor = FLinearColor(0.08f, 0.10f, 0.13f, 1.0f);
            P.FogDensityScale = 0.68f;
            P.FogMaxOpacityBoost = 0.00f;
            P.FogMinStartDistCm = 15000.0f;
            P.RoadWetness = 0.06f;
            P.SunGlowBase = 0.030f;
            P.SunGlowColor = FLinearColor(1.0f, 0.95f, 0.84f, 1.0f);
            P.PuddleSkyTint = FLinearColor(0.32f, 0.66f, 0.94f, 1.0f);
        }
        else if (MapId == TEXT("coast-final"))
        {
            P.ExposureBias = 1.62f;
            P.SunIntensityScale = 0.96f;
            P.SunMinTemperatureK = 4150.0f;
            P.SkyAtmoLumScale = 1.0f;
            P.SkyAtmoMieScale = 0.85f;
            P.FogDesaturate = 0.0f;
            P.Saturation = FVector4(1.08, 1.10, 1.15, 1.0);
            P.Contrast = FVector4(1.04, 1.04, 1.04, 1.0);
            P.Gamma = FVector4(1.012, 1.018, 1.032, 1.0);
            P.Gain = FVector4(1.000, 1.000, 1.000, 1.0);
            P.Offset = FVector4(0.0, 0.0, 0.0, 0.0);
            P.BloomIntensity = 0.13f;
            P.BloomThreshold = 2.50f;
            P.VignetteIntensity = 0.09f;
            P.SkyLiftScale = 1.98f;
            P.SkyColorNeutralize = 0.0f;
            P.MinLowerHemiColor = FLinearColor(0.14f, 0.12f, 0.16f, 1.0f);
            P.FogDensityScale = 0.72f;
            P.FogMaxOpacityBoost = 0.00f;
            P.FogMinStartDistCm = 13000.0f;
            P.RoadWetness = 0.34f;
            P.SunGlowBase = 0.032f;
            P.SunGlowColor = FLinearColor(1.0f, 0.72f, 0.42f, 1.0f);
            P.PuddleSkyTint = FLinearColor(0.86f, 0.56f, 0.42f, 1.0f);
        }
        else if (MapId == TEXT("budget-valley"))
        {
            P.ExposureBias = 1.42f;
            P.SunIntensityScale = 1.00f;
            P.Saturation = FVector4(1.08, 1.12, 1.14, 1.0);
            P.Contrast = FVector4(1.04, 1.04, 1.04, 1.0);
            P.Gamma = FVector4(1.000, 1.008, 1.014, 1.0);
            P.Gain = FVector4(1.000, 1.000, 1.000, 1.0);
            P.Offset = FVector4(0.0, 0.0, 0.0, 0.0);
            P.BloomIntensity = 0.12f;
            P.BloomThreshold = 2.40f;
            P.VignetteIntensity = 0.10f;
            P.SkyLiftScale = 1.42f;
            P.SkyColorNeutralize = 0.0f;
            P.MinLowerHemiColor = FLinearColor(0.11f, 0.15f, 0.15f, 1.0f);
            P.FogDensityScale = 0.78f;
            P.FogMaxOpacityBoost = 0.00f;
            P.FogMinStartDistCm = 12000.0f;
            P.RoadWetness = 0.34f;
            P.SunGlowBase = 0.030f;
            P.SunGlowColor = FLinearColor(0.88f, 0.98f, 0.94f, 1.0f);
            P.PuddleSkyTint = FLinearColor(0.32f, 0.70f, 0.82f, 1.0f);
        }
        else if (MapId == TEXT("ridge-club"))
        {
            P.ExposureBias = 1.24f;
            P.SunIntensityScale = 0.98f;
            P.Saturation = FVector4(1.10, 1.10, 1.14, 1.0);
            P.Contrast = FVector4(1.05, 1.05, 1.05, 1.0);
            P.Gamma = FVector4(1.002, 1.006, 1.016, 1.0);
            P.Gain = FVector4(1.000, 1.000, 1.000, 1.0);
            P.Offset = FVector4(0.0, 0.0, 0.0, 0.0);
            P.BloomIntensity = 0.12f;
            P.BloomThreshold = 2.45f;
            P.VignetteIntensity = 0.10f;
            P.SkyLiftScale = 1.08f;
            P.SkyColorNeutralize = 0.0f;
            P.MinLowerHemiColor = FLinearColor(0.09f, 0.09f, 0.11f, 1.0f);
            P.FogDensityScale = 0.72f;
            P.FogMinStartDistCm = 13500.0f;
            P.RoadWetness = 0.10f;
            P.SunGlowBase = 0.032f;
            P.SunGlowColor = FLinearColor(1.0f, 0.84f, 0.54f, 1.0f);
            P.PuddleSkyTint = FLinearColor(0.50f, 0.68f, 0.88f, 1.0f);
        }
        else if (MapId == TEXT("budget-bend"))
        {
            P.ExposureBias = 1.22f;
            P.SunIntensityScale = 0.98f;
            P.Saturation = FVector4(1.10, 1.12, 1.16, 1.0);
            P.Contrast = FVector4(1.04, 1.04, 1.04, 1.0);
            P.Gamma = FVector4(1.002, 1.006, 1.015, 1.0);
            P.Gain = FVector4(1.000, 1.000, 1.000, 1.0);
            P.Offset = FVector4(0.0, 0.0, 0.0, 0.0);
            P.BloomIntensity = 0.12f;
            P.BloomThreshold = 2.45f;
            P.VignetteIntensity = 0.10f;
            P.SkyLiftScale = 1.04f;
            P.SkyColorNeutralize = 0.0f;
            P.MinLowerHemiColor = FLinearColor(0.09f, 0.10f, 0.12f, 1.0f);
            P.FogDensityScale = 0.68f;
            P.FogMinStartDistCm = 14500.0f;
            P.RoadWetness = 0.06f;
            P.SunGlowBase = 0.030f;
            P.SunGlowColor = FLinearColor(1.0f, 0.90f, 0.70f, 1.0f);
            P.PuddleSkyTint = FLinearColor(0.42f, 0.68f, 0.92f, 1.0f);
        }
        else if (MapId == TEXT("coastal-loop"))
        {
            P.ExposureBias = 1.16f;
            P.SunIntensityScale = 0.96f;
            P.Saturation = FVector4(1.10, 1.14, 1.18, 1.0);
            P.Contrast = FVector4(1.04, 1.04, 1.04, 1.0);
            P.Gamma = FVector4(1.000, 1.006, 1.016, 1.0);
            P.Gain = FVector4(1.000, 1.000, 1.000, 1.0);
            P.Offset = FVector4(0.0, 0.0, 0.0, 0.0);
            P.BloomIntensity = 0.12f;
            P.BloomThreshold = 2.45f;
            P.VignetteIntensity = 0.10f;
            P.SkyLiftScale = 1.02f;
            P.SkyColorNeutralize = 0.0f;
            P.MinLowerHemiColor = FLinearColor(0.08f, 0.11f, 0.14f, 1.0f);
            P.FogDensityScale = 0.66f;
            P.FogMinStartDistCm = 15500.0f;
            P.RoadWetness = 0.05f;
            P.SunGlowBase = 0.030f;
            P.SunGlowColor = FLinearColor(1.0f, 0.95f, 0.84f, 1.0f);
            P.PuddleSkyTint = FLinearColor(0.28f, 0.70f, 0.96f, 1.0f);
        }
        return P;
    }
}

class FCoastalCareerModule : public FDefaultGameModuleImpl
{
public:
    virtual void StartupModule() override
    {
        TrackShaderFileCache();
    }

    virtual void ShutdownModule() override
    {
        FShaderPipelineCache::GetCacheOpenedDelegate().Remove(ShaderCacheOpenedHandle);
        FShaderPipelineCache::GetPrecompilationCompleteDelegate().Remove(ShaderCacheCompletedHandle);
        ShaderCacheOpenedHandle.Reset();
        ShaderCacheCompletedHandle.Reset();
    }
};

IMPLEMENT_PRIMARY_GAME_MODULE(FCoastalCareerModule, CoastalCareerUE, "CoastalCareerUE");

ACareerInstances::ACareerInstances()
{
    Instances = CreateDefaultSubobject<UHierarchicalInstancedStaticMeshComponent>(TEXT("Instances"));
    Instances->SetCollisionEnabled(ECollisionEnabled::NoCollision);
    SetRootComponent(Instances);
}

void ACareerHud::DrawHUD()
{
    Super::DrawHUD();
}

ACareerBridgeGameMode::ACareerBridgeGameMode()
{
    DefaultPawnClass = nullptr;
    HUDClass = ACareerHud::StaticClass();
    PrimaryActorTick.bCanEverTick = true;

    // 硬引用全局氛围 MPC 与后处理材质，确保 UE5 独立版 Cook/Pak 自动打包两者
    static ConstructorHelpers::FObjectFinder<UMaterialParameterCollection> MpcFinder(
        TEXT("/Game/CoastSprint/Materials/MPC_CoastalAtmosphere.MPC_CoastalAtmosphere"));
    if (MpcFinder.Succeeded())
    {
        AtmosphereMPC = MpcFinder.Object;
    }
    static ConstructorHelpers::FObjectFinder<UMaterialInterface> PpFinder(
        AtmosphereMaterialPath);
    if (PpFinder.Succeeded())
    {
        AtmospherePostProcessMat = PpFinder.Object;
    }
    static ConstructorHelpers::FObjectFinder<UMaterialInterface> FsPpFinder(
        TEXT("/Game/Maps/FourSeasons/Materials/M_PP_FourSeasons.M_PP_FourSeasons"));
    if (FsPpFinder.Succeeded())
    {
        FourSeasonsPostProcessMat = FsPpFinder.Object;
    }
    static ConstructorHelpers::FObjectFinder<UStaticMesh> FsLeafFinder(
        TEXT("/Game/Maps/FourSeasons/FX/SM_FS_Leaf.SM_FS_Leaf"));
    if (FsLeafFinder.Succeeded())
    {
        FourSeasonsLeafMesh = FsLeafFinder.Object;
    }
    static ConstructorHelpers::FObjectFinder<UStaticMesh> FsRainFinder(
        TEXT("/Game/Maps/FourSeasons/FX/SM_FS_RainStreak.SM_FS_RainStreak"));
    if (FsRainFinder.Succeeded())
    {
        FourSeasonsRainMesh = FsRainFinder.Object;
    }
    static ConstructorHelpers::FObjectFinder<UStaticMesh> FsBoltFinder(
        TEXT("/Game/Maps/FourSeasons/FX/SM_FS_LightningBolt.SM_FS_LightningBolt"));
    if (FsBoltFinder.Succeeded())
    {
        FourSeasonsBoltMesh = FsBoltFinder.Object;
    }
    static ConstructorHelpers::FObjectFinder<UStaticMesh> FsSprayFinder(
        TEXT("/Game/Maps/FourSeasons/FX/SM_FS_Spray.SM_FS_Spray"));
    if (FsSprayFinder.Succeeded())
    {
        FourSeasonsSprayMesh = FsSprayFinder.Object;
    }

    // 硬引用 3D 驾驶舱与方向盘/指针静态网格，确保 Cook/Pak 自动打包入独立版
    static ConstructorHelpers::FObjectFinder<UStaticMesh> CockpitShellFinder(
        CockpitShellPath);
    if (CockpitShellFinder.Succeeded())
    {
        CockpitShellMesh = CockpitShellFinder.Object;
    }
    static ConstructorHelpers::FObjectFinder<UStaticMesh> CockpitWheelFinder(
        CockpitWheelPath);
    if (CockpitWheelFinder.Succeeded())
    {
        CockpitSteeringWheelMesh = CockpitWheelFinder.Object;
    }
    static ConstructorHelpers::FObjectFinder<UStaticMesh> CockpitNeedleFinder(
        CockpitNeedlePath);
    if (CockpitNeedleFinder.Succeeded())
    {
        CockpitNeedleMesh = CockpitNeedleFinder.Object;
    }

    // 硬引用生涯赛段 3D 提示标线/龙门基础网格与曝光不变发光材质，确保 Cook/Pak 自动打包
    static ConstructorHelpers::FObjectFinder<UStaticMesh> MarkerCubeFinder(
        TEXT("/Engine/BasicShapes/Cube.Cube"));
    if (MarkerCubeFinder.Succeeded())
    {
        MarkerCubeMesh = MarkerCubeFinder.Object;
    }
    static ConstructorHelpers::FObjectFinder<UStaticMesh> MarkerCylFinder(
        TEXT("/Engine/BasicShapes/Cylinder.Cylinder"));
    if (MarkerCylFinder.Succeeded())
    {
        MarkerCylinderMesh = MarkerCylFinder.Object;
    }
    static ConstructorHelpers::FObjectFinder<UMaterialInterface> MarkerMatFinder(
        LensMaterialPath);
    if (MarkerMatFinder.Succeeded())
    {
        MarkerBaseMat = MarkerMatFinder.Object;
    }
}

const FSimEventItem* ACareerBridgeGameMode::FindEventById(const FString& EventId) const
{
    for (const FSimEventItem& Ev : CareerEvents)
    {
        if (Ev.Id == EventId)
        {
            return &Ev;
        }
    }
    return CareerEvents.Num() > 0 ? &CareerEvents[0] : nullptr;
}

bool ACareerBridgeGameMode::IsPartInstalled(const FString& PartId) const
{
    for (const FSimPartItem& P : TuningParts)
    {
        if (P.Id == PartId)
        {
            return P.bInstalled;
        }
    }
    return false;
}

const FSimSetupGroup* ACareerBridgeGameMode::FindSetupGroup(const FString& GroupId) const
{
    for (const FSimSetupGroup& G : SetupGroups)
    {
        if (G.Id == GroupId)
        {
            return &G;
        }
    }
    return SetupGroups.Num() > 0 ? &SetupGroups[0] : nullptr;
}

const FSimSetupField* ACareerBridgeGameMode::FindSetupField(const FString& Key) const
{
    for (const FSimSetupField& F : SetupFields)
    {
        if (F.Key == Key)
        {
            return &F;
        }
    }
    return nullptr;
}

void ACareerBridgeGameMode::StepSetupField(const FString& Key, int32 Dir)
{
    for (FSimSetupField& F : SetupFields)
    {
        if (F.Key == Key)
        {
            if (F.bLocked)
            {
                StatusNotice = TEXT("该车阻尼为原厂固定调校");
                return;
            }
            const double NextVal = FMath::Clamp(F.Value + F.Step * double(Dir), F.Low, F.High);
            const double Scale = FMath::Pow(10.0, double(F.Decimals + 1));
            const double Rounded = FMath::RoundToDouble(NextVal * Scale) / Scale;
            if (FMath::IsNearlyEqual(Rounded, F.Value, 1e-4))
            {
                return;
            }
            F.Value = Rounded;
            SendJsonCommand(FString::Printf(TEXT("{\"op\":\"set_setup\",\"key\":\"%s\",\"value\":%.4f}"), *Key, Rounded));
            return;
        }
    }
}

FString ACareerBridgeGameMode::GarageReturnLabel() const
{
    if (GarageReturnScreen == EAtelierScreen::CareerBrief) return TEXT("‹  返回简报");
    if (GarageReturnScreen == EAtelierScreen::CareerBoard) return TEXT("‹  返回赛事");
    if (GarageReturnScreen == EAtelierScreen::MapSelect) return TEXT("‹  返回探索");
    if (GarageReturnScreen == EAtelierScreen::EndlessHighway) return TEXT("‹  返回巡航");
    return TEXT("‹  返回首页");
}

void ACareerBridgeGameMode::InitializeDefaultMapCatalog()
{
    if (MapCatalog.Num() > 0)
    {
        return;
    }
    auto AddMap = [this](
        const TCHAR* Id,
        const TCHAR* Name,
        const TCHAR* Theme,
        const TCHAR* Subtitle,
        const TCHAR* UeLevel,
        const TCHAR* SplineName,
        const TCHAR* Track,
        const TCHAR* RoadShape,
        int32 Seed,
        double Distance,
        const TCHAR* Category,
        const TCHAR* Thumb,
        const TCHAR* DefaultEventId)
    {
        FSimMapItem M;
        M.Id = Id;
        M.Name = Name;
        M.Theme = Theme;
        M.Subtitle = Subtitle;
        M.UeLevel = UeLevel;
        M.SplineName = SplineName;
        M.Track = Track;
        M.RoadShape = RoadShape;
        M.Seed = Seed;
        M.Distance = Distance;
        M.Category = Category;
        M.Thumb = Thumb;
        M.DefaultEventId = DefaultEventId;
        MapCatalog.Add(MoveTemp(M));
    };

    // 三大驾驶世界（全局动态四季/天时/雷暴/夜幕全图通用）
    AddMap(TEXT("coastal-corridor"), TEXT("海滨山海长廊"), TEXT("山海高速 · 碧海灯塔"),
        TEXT("依山傍海的起伏海崖公路，海风、灯塔与无尽地平线一路延伸。"),
        TEXT("/Game/Maps/FourSeasons/FourSeasons"), TEXT("FourSeasons"), TEXT("endless"), TEXT("hills"),
        53, 5000.0, TEXT("海滨高速"), TEXT("maps/coastal-corridor.png"), TEXT("coast-first-drive"));
    MapCatalog.Last().TileAdvanceM = AMBER_TILE_ADVANCE_M;
    MapCatalog.Last().bIsEndless = true;

    AddMap(TEXT("mountain-touge"), TEXT("云岭盘山绝壁"), TEXT("高山险道 · 云海发卡"),
        TEXT("穿越防落石明洞与五连发卡弯，在云海与峭壁间直面百米落差。"),
        TEXT("/Game/Maps/MountainTouge/MountainTouge"), TEXT("MountainTouge"), TEXT("coastal"), TEXT("mountain-touge"),
        11, 4143.6, TEXT("盘山绝壁"), TEXT("maps/mountain-touge.png"), TEXT("touge-climb"));

    AddMap(TEXT("metro-interchange"), TEXT("繁华都会立交"), TEXT("都市环线 · 霓虹高架"),
        TEXT("穿梭商业霓虹大道、下穿隧道、双层螺旋立交与港湾跨海大桥。"),
        TEXT("/Game/Maps/MetroInterchange/MetroInterchange"), TEXT("MetroInterchange"), TEXT("coastal"), TEXT("metro-interchange"),
        29, 5905.3, TEXT("都会立交"), TEXT("maps/metro-interchange.png"), TEXT("metro-rush"));
}

FString ACareerBridgeGameMode::CurrentUeLevelShortName() const
{
    UWorld* World = GetWorld();
    return World ? NormalizeLevelShortName(World->GetMapName()) : TEXT("FourSeasons");
}

bool ACareerBridgeGameMode::IsOnUeLevel(const FString& TargetLevel) const
{
    if (TargetLevel.IsEmpty())
    {
        return true;
    }
    return CurrentUeLevelShortName().Equals(NormalizeLevelShortName(TargetLevel), ESearchCase::IgnoreCase);
}

const FSimMapItem* ACareerBridgeGameMode::FindMapById(const FString& MapId) const
{
    FString Canonical = MapId;
    if (Canonical == TEXT("four-seasons") || Canonical == TEXT("expressway-amber")
        || Canonical == TEXT("expressway-morning") || Canonical == TEXT("coast-club")
        || Canonical == TEXT("coast-final"))
    {
        Canonical = TEXT("coastal-corridor");
    }
    else if (Canonical == TEXT("ridge-club") || Canonical == TEXT("budget-valley")
        || Canonical == TEXT("budget-bend"))
    {
        Canonical = TEXT("mountain-touge");
    }
    else if (Canonical == TEXT("coastal-loop"))
    {
        Canonical = TEXT("metro-interchange");
    }
    for (const FSimMapItem& M : MapCatalog)
    {
        if (M.Id == Canonical)
        {
            return &M;
        }
    }
    return MapCatalog.Num() > 0 ? &MapCatalog[0] : nullptr;
}

const FSimMapItem* ACareerBridgeGameMode::FindMapByLevel(const FString& LevelPathOrName) const
{
    const FString TargetShort = NormalizeLevelShortName(LevelPathOrName);
    for (const FSimMapItem& M : MapCatalog)
    {
        if (NormalizeLevelShortName(M.UeLevel).Equals(TargetShort, ESearchCase::IgnoreCase)
            || M.SplineName.Equals(TargetShort, ESearchCase::IgnoreCase))
        {
            return &M;
        }
    }
    return nullptr;
}

void ACareerBridgeGameMode::ApplyActiveMapMetaFromCatalog()
{
    const FSimMapItem* Active = FindMapById(ActiveMapId);
    if (!Active)
    {
        Active = FindMapByLevel(CurrentUeLevelShortName());
    }
    if (Active)
    {
        ActiveMapId = Active->Id;
        ActiveUeLevel = Active->UeLevel;
        ActiveSplineName = Active->SplineName;
        ActiveMapName = Active->Name;
        ActiveMapTheme = Active->Theme;
        GoalDistanceM = Active->Distance;
    }
    for (FSimMapItem& M : MapCatalog)
    {
        M.bActive = (M.Id == ActiveMapId);
    }
    if (SelectedMapId.IsEmpty() || FindMapById(SelectedMapId)->Id != SelectedMapId)
    {
        SelectedMapId = ActiveMapId;
    }
}

double ACareerBridgeGameMode::DefaultStartStationM() const
{
    return IsClosedLoopMap() ? 0.0 : 8.0;
}

void ACareerBridgeGameMode::SyncBoardChapterToSelectedEvent()
{
    if (const FSimEventItem* Ev = FindEventById(SelectedEventId))
    {
        BoardChapter = FMath::Clamp(Ev->Chapter, 0, 2);
    }
}

void ACareerBridgeGameMode::ResetSettingsDetailForCategory()
{
    if (SettingsCategory == 0)
    {
        SettingsDetailTitle = TEXT("显示模式");
        SettingsDetailMeta = TEXT("默认：窗口模式  ·  立即生效");
        SettingsDetailBody = TEXT("在窗口、无边框全屏或独占全屏之间切换。无边框全屏兼顾切屏便捷与沉浸感。");
    }
    else if (SettingsCategory == 1)
    {
        SettingsDetailTitle = TEXT("主音量");
        SettingsDetailMeta = TEXT("默认：100%  ·  立即生效");
        SettingsDetailBody = TEXT("全局总音量。归零时静音引擎、胎噪、碰撞、电台与提示音。");
    }
    else if (SettingsCategory == 2)
    {
        SettingsDetailTitle = TEXT("驾控模式");
        SettingsDetailMeta = TEXT("默认：标准驾控  ·  下次发车生效");
        SettingsDetailBody = TEXT("标准驾控针对键盘优化了渐进转向与防抖手感；拟真模拟关闭速度敏感转向辅助，保留原始转向动态。");
    }
    else
    {
        SettingsDetailTitle = TEXT("默认驾驶视角");
        SettingsDetailMeta = TEXT("默认：标准追车  ·  立即生效");
        SettingsDetailBody = TEXT("选择默认驾驶视角：标准追车、远景追车、宽广远景或 3D 驾驶舱。行驶途中随时按 C 键切换。");
    }
}

void ACareerBridgeGameMode::NavigateTo(EAtelierScreen NextScreen, bool bFromPause)
{
    CurrentScreen = NextScreen;
    GarageHoldOrbitDir = 0;
    bSettingsFromPause = (NextScreen == EAtelierScreen::Settings) ? bFromPause : false;
    StatusNotice.Empty();
    if (NextScreen == EAtelierScreen::CareerBoard)
    {
        SyncBoardChapterToSelectedEvent();
    }
    else if (NextScreen == EAtelierScreen::Settings)
    {
        ResetSettingsDetailForCategory();
    }
    SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
    if (NextScreen != EAtelierScreen::Settings)
    {
        SendJsonCommand(TEXT("{\"op\":\"set_music_preview\",\"enabled\":false}"));
    }
    else if (SettingsCategory == 1)
    {
        SendJsonCommand(TEXT("{\"op\":\"set_music_preview\",\"enabled\":true}"));
    }
    ++StateRevision;
}

void ACareerBridgeGameMode::OpenGarageFrom(EAtelierScreen ReturnTarget)
{
    GarageReturnScreen = ReturnTarget;
    NavigateTo(EAtelierScreen::Garage);
}

FString ACareerBridgeGameMode::MapIdForAiScenario(const FString& ScenarioId) const
{
    if (ScenarioId == TEXT("ridge-club") || ScenarioId == TEXT("mountain-touge")) return TEXT("mountain-touge");
    if (ScenarioId == TEXT("coastal-loop") || ScenarioId == TEXT("adversarial-amber")
        || ScenarioId == TEXT("metro-interchange"))
    {
        return TEXT("metro-interchange");
    }
    return TEXT("coastal-corridor");
}

void ACareerBridgeGameMode::LaunchAiTrialOnScenario(
    const FString& ScenarioId,
    const FString& SurfaceId,
    int32 TrafficCount,
    const FString& ChallengeId)
{
    const FString TargetMapId = MapIdForAiScenario(ScenarioId);
    const FSimMapItem* Map = FindMapById(TargetMapId);
    const FString JsonCmd = FString::Printf(
        TEXT("{\"op\":\"trial_ai_training\",\"challenge_id\":\"%s\",\"scenario_id\":\"%s\",\"surface_id\":\"%s\",\"traffic\":%d}"),
        *ChallengeId, *ScenarioId, *SurfaceId, TrafficCount);
    if (!Map || IsOnUeLevel(Map->UeLevel))
    {
        SendJsonCommand(JsonCmd);
        return;
    }
    if (bLevelTransitioning || Map->UeLevel.IsEmpty()) return;
    bLevelTransitioning = true;
    bLaunchingRun = true;
    StatusNotice = TEXT("载入赛道带教场景…");
    ++StateRevision;
    SendJsonCommand(TEXT("{\"op\":\"set_music_preview\",\"enabled\":false}"));
    ShutdownEmbeddedSimBackend();
    ShutdownUdpBridge();
    const FString ModeStr = Map->bIsEndless ? TEXT("endless") : TEXT("free_drive");
    const FString Options = FString::Printf(
        TEXT("?MapId=%s?RunMode=%s?AutoStart=2?Screen=AiTraining?AiChallenge=%s?AiScenario=%s?AiSurface=%s?AiTraffic=%d?Redirected=1"),
        *Map->Id, *ModeStr, *ChallengeId, *ScenarioId, *SurfaceId, TrafficCount);
    UGameplayStatics::OpenLevel(this, FName(*Map->UeLevel), true, Options);
}

void ACareerBridgeGameMode::LaunchAiLiveEvolution(
    const FString& ChallengeId,
    const FString& ScenarioId,
    const FString& SurfaceId,
    const FString& StylePreset,
    const FString& InitMode,
    int32 TrafficCount)
{
    const FString TargetMapId = MapIdForAiScenario(ScenarioId);
    const FSimMapItem* Map = FindMapById(TargetMapId);
    const FString JsonCmd = FString::Printf(
        TEXT("{\"op\":\"start_live_evolution\",\"challenge_id\":\"%s\",\"scenario_id\":\"%s\",\"surface_id\":\"%s\",\"style_preset\":\"%s\",\"init_mode\":\"%s\",\"traffic\":%d}"),
        *ChallengeId, *ScenarioId, *SurfaceId, *StylePreset, *InitMode, TrafficCount);
    if (!Map || IsOnUeLevel(Map->UeLevel))
    {
        SendJsonCommand(JsonCmd);
        return;
    }
    if (bLevelTransitioning || Map->UeLevel.IsEmpty()) return;
    bLevelTransitioning = true;
    bLaunchingRun = true;
    StatusNotice = TEXT("载入 3D 群车演化赛道…");
    ++StateRevision;
    SendJsonCommand(TEXT("{\"op\":\"set_music_preview\",\"enabled\":false}"));
    ShutdownEmbeddedSimBackend();
    ShutdownUdpBridge();
    const FString ModeStr = Map->bIsEndless ? TEXT("endless") : TEXT("free_drive");
    const FString Options = FString::Printf(
        TEXT("?MapId=%s?RunMode=%s?AutoStart=4?Screen=AiTraining?AiScenario=%s?AiSurface=%s?AiTraffic=%d?AiChallenge=%s?AiStyle=%s?AiInit=%s?Redirected=1"),
        *Map->Id, *ModeStr, *ScenarioId, *SurfaceId, TrafficCount, *ChallengeId, *StylePreset, *InitMode);
    UGameplayStatics::OpenLevel(this, FName(*Map->UeLevel), true, Options);
}

void ACareerBridgeGameMode::LaunchAiGrandPrix(const FString& ScenarioId, const FString& SurfaceId)
{
    const FString TargetMapId = MapIdForAiScenario(ScenarioId);
    const FSimMapItem* Map = FindMapById(TargetMapId);
    const FString JsonCmd = FString::Printf(
        TEXT("{\"op\":\"start_ai_grand_prix\",\"scenario_id\":\"%s\",\"surface_id\":\"%s\"}"),
        *ScenarioId, *SurfaceId);
    if (!Map || IsOnUeLevel(Map->UeLevel))
    {
        SendJsonCommand(JsonCmd);
        return;
    }
    if (bLevelTransitioning || Map->UeLevel.IsEmpty()) return;
    bLevelTransitioning = true;
    bLaunchingRun = true;
    StatusNotice = TEXT("载入 6 车 AI 锦标赛赛道…");
    ++StateRevision;
    SendJsonCommand(TEXT("{\"op\":\"set_music_preview\",\"enabled\":false}"));
    ShutdownEmbeddedSimBackend();
    ShutdownUdpBridge();
    const FString ModeStr = Map->bIsEndless ? TEXT("endless") : TEXT("free_drive");
    const FString Options = FString::Printf(
        TEXT("?MapId=%s?RunMode=%s?AutoStart=5?Screen=AiTraining?AiScenario=%s?AiSurface=%s?Redirected=1"),
        *Map->Id, *ModeStr, *ScenarioId, *SurfaceId);
    UGameplayStatics::OpenLevel(this, FName(*Map->UeLevel), true, Options);
}

void ACareerBridgeGameMode::LaunchAiRival1v1(const FString& ScenarioId, const FString& SurfaceId)
{
    const FString TargetMapId = MapIdForAiScenario(ScenarioId);
    const FSimMapItem* Map = FindMapById(TargetMapId);
    const FString JsonCmd = FString::Printf(
        TEXT("{\"op\":\"start_ai_rival_1v1\",\"scenario_id\":\"%s\",\"surface_id\":\"%s\"}"),
        *ScenarioId, *SurfaceId);
    if (!Map || IsOnUeLevel(Map->UeLevel))
    {
        SendJsonCommand(JsonCmd);
        return;
    }
    if (bLevelTransitioning || Map->UeLevel.IsEmpty()) return;
    bLevelTransitioning = true;
    bLaunchingRun = true;
    StatusNotice = TEXT("载入 1v1 宿敌对决赛道…");
    ++StateRevision;
    SendJsonCommand(TEXT("{\"op\":\"set_music_preview\",\"enabled\":false}"));
    ShutdownEmbeddedSimBackend();
    ShutdownUdpBridge();
    const FString ModeStr = Map->bIsEndless ? TEXT("endless") : TEXT("free_drive");
    const FString Options = FString::Printf(
        TEXT("?MapId=%s?RunMode=%s?AutoStart=6?Screen=AiTraining?AiScenario=%s?AiSurface=%s?Redirected=1"),
        *Map->Id, *ModeStr, *ScenarioId, *SurfaceId);
    UGameplayStatics::OpenLevel(this, FName(*Map->UeLevel), true, Options);
}

void ACareerBridgeGameMode::OpenAiTraining()
{
    const FSimMapItem* Map = FindMapById(TEXT("coastal-corridor"));
    if (!Map)
    {
        return;
    }
    if (IsOnUeLevel(Map->UeLevel))
    {
        NavigateTo(EAtelierScreen::AiTraining);
        return;
    }
    SwitchToLevel(Map->UeLevel, Map->Id, Map->DefaultEventId, TEXT("endless"), false, TEXT("AiTraining"));
}

void ACareerBridgeGameMode::NavigateBack()
{
    SendJsonCommand(TEXT("{\"op\":\"set_music_preview\",\"enabled\":false}"));
    StatusNotice.Empty();
    if (CurrentScreen == EAtelierScreen::Settings && bSettingsFromPause)
    {
        bSettingsFromPause = false;
        CurrentScreen = EAtelierScreen::Home;
        SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
        ++StateRevision;
        return;
    }
    if (CurrentScreen == EAtelierScreen::Garage)
    {
        NavigateTo(GarageReturnScreen);
        return;
    }
    if (CurrentScreen == EAtelierScreen::CareerBrief)
    {
        NavigateTo(EAtelierScreen::CareerBoard);
        return;
    }
    if (CurrentScreen != EAtelierScreen::Home)
    {
        NavigateTo(EAtelierScreen::Home);
    }
}

void ACareerBridgeGameMode::ActivateHomeCard(int32 CardIdx)
{
    HomeSelectedCard = FMath::Clamp(CardIdx, 0, 2);
    if (HomeSelectedCard == 0)
    {
        NavigateTo(EAtelierScreen::CareerBoard);
    }
    else if (HomeSelectedCard == 1)
    {
        SelectedEndlessMapId = ActiveMapId;
        NavigateTo(EAtelierScreen::EndlessHighway);
    }
    else
    {
        SelectedMapId = ActiveMapId;
        NavigateTo(EAtelierScreen::MapSelect);
    }
}

void ACareerBridgeGameMode::StartRunSafe(const FString& Op)
{
    StartRunJsonSafe(FString::Printf(TEXT("{\"op\":\"%s\"}"), *Op));
}

void ACareerBridgeGameMode::StartRunJsonSafe(const FString& JsonBody)
{
    if (bLaunchingRun || bLevelTransitioning)
    {
        return;
    }
    bLaunchingRun = true;
    LaunchRequestTime = FPlatformTime::Seconds();
    SendJsonCommand(TEXT("{\"op\":\"set_music_preview\",\"enabled\":false}"));
    SendJsonCommand(JsonBody);
    ++StateRevision;
}

void ACareerBridgeGameMode::SwitchToLevel(
    const FString& TargetLevel,
    const FString& MapId,
    const FString& EventId,
    const FString& Mode,
    bool bAutoStart,
    const FString& ScreenName,
    const FString& InTrafficDensity)
{
    if (bLevelTransitioning || TargetLevel.IsEmpty())
    {
        return;
    }
    bLevelTransitioning = true;
    bLaunchingRun = bAutoStart;
    StatusNotice = TEXT("载入中…");
    ++StateRevision;

    SendJsonCommand(TEXT("{\"op\":\"set_music_preview\",\"enabled\":false}"));
    ShutdownEmbeddedSimBackend();
    ShutdownUdpBridge();

    const FString UseDensity = !InTrafficDensity.IsEmpty() ? InTrafficDensity : TrafficDensity;
    FString Options = FString::Printf(
        TEXT("?MapId=%s?RunMode=%s?AutoStart=%d?Screen=%s?Redirected=1"),
        *MapId,
        Mode.IsEmpty() ? TEXT("free_drive") : *Mode,
        bAutoStart ? 1 : 0,
        ScreenName.IsEmpty() ? TEXT("Home") : *ScreenName);
    if (!EventId.IsEmpty())
    {
        Options += FString::Printf(TEXT("?EventId=%s"), *EventId);
    }
    if (!UseDensity.IsEmpty())
    {
        Options += FString::Printf(TEXT("?TrafficDensity=%s"), *UseDensity);
    }
    UE_LOG(LogTemp, Log, TEXT("Switching UE5 level -> %s (Options: %s)"), *TargetLevel, *Options);
    UGameplayStatics::OpenLevel(this, FName(*TargetLevel), true, Options);
}

void ACareerBridgeGameMode::StartCareerEvent(const FString& EventId)
{
    const FSimEventItem* Ev = FindEventById(EventId);
    const FString TargetEventId = Ev ? Ev->Id : EventId;
    FString TargetMapId = (Ev && !Ev->MapId.IsEmpty()) ? Ev->MapId : ActiveMapId;
    FString TargetLevel = (Ev && !Ev->UeLevel.IsEmpty()) ? Ev->UeLevel : TEXT("");
    if (TargetLevel.IsEmpty())
    {
        if (const FSimMapItem* Map = FindMapById(TargetMapId))
        {
            TargetLevel = Map->UeLevel;
            TargetMapId = Map->Id;
        }
    }

    SelectedEventId = TargetEventId;
    SyncBoardChapterToSelectedEvent();
    RunMode = TEXT("career");
    ApplyDefaultEventSpec(TargetEventId);

    if (IsOnUeLevel(TargetLevel))
    {
        StartRunJsonSafe(FString::Printf(TEXT("{\"op\":\"start_career\",\"event_id\":\"%s\"}"), *TargetEventId));
    }
    else
    {
        SwitchToLevel(TargetLevel, TargetMapId, TargetEventId, TEXT("career"), true, TEXT("Home"));
    }
}

void ACareerBridgeGameMode::StartFreeDriveOnMap(const FString& MapId)
{
    const FSimMapItem* Map = FindMapById(MapId);
    const FString TargetMapId = Map ? Map->Id : ActiveMapId;
    const FString TargetLevel = Map ? Map->UeLevel : ActiveUeLevel;
    const FString DefaultEv = Map ? Map->DefaultEventId : TEXT("");

    SelectedMapId = TargetMapId;
    RunMode = TEXT("free_drive");

    if (IsOnUeLevel(TargetLevel))
    {
        StartRunJsonSafe(FString::Printf(TEXT("{\"op\":\"start_free_drive\",\"map_id\":\"%s\"}"), *TargetMapId));
    }
    else
    {
        SwitchToLevel(TargetLevel, TargetMapId, DefaultEv, TEXT("free_drive"), true, TEXT("Home"));
    }
}

void ACareerBridgeGameMode::SetTrafficDensityPreference(const FString& Density)
{
    if (Density != TEXT("light") && Density != TEXT("normal") && Density != TEXT("busy"))
    {
        return;
    }
    TrafficDensity = Density;
    SendJsonCommand(FString::Printf(TEXT("{\"op\":\"set_traffic_density\",\"density\":\"%s\"}"), *Density));
    SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
    ++StateRevision;
}

void ACareerBridgeGameMode::StartEndlessHighway(const FString& MapId, const FString& Density, bool bChallenge)
{
    const FSimMapItem* Map = FindMapById(MapId.IsEmpty() ? SelectedEndlessMapId : MapId);
    const FString TargetMapKey = Map ? Map->Id : TEXT("coastal-corridor");
    const FString TargetLevel = Map ? Map->UeLevel : TEXT("/Game/Maps/FourSeasons/FourSeasons");
    const FString UseDensity = (Density == TEXT("light") || Density == TEXT("busy")) ? Density : TEXT("normal");
    const FString ModeStr = bChallenge ? TEXT("distance_challenge") : TEXT("endless");

    SelectedEndlessMapId = TargetMapKey;
    TrafficDensity = UseDensity;
    bEndlessChallenge = bChallenge;
    RunMode = ModeStr;

    if (IsOnUeLevel(TargetLevel))
    {
        StartRunJsonSafe(FString::Printf(
            TEXT("{\"op\":\"start_endless\",\"map_id\":\"%s\",\"traffic_density\":\"%s\",\"challenge\":%s}"),
            *TargetMapKey,
            *UseDensity,
            bChallenge ? TEXT("true") : TEXT("false")));
    }
    else
    {
        SwitchToLevel(TargetLevel, TargetMapKey, TEXT(""), ModeStr, true, TEXT("Home"), UseDensity);
    }
}

void ACareerBridgeGameMode::PreviewMapScene(const FString& MapId)
{
    const FSimMapItem* Map = FindMapById(MapId);
    if (!Map)
    {
        return;
    }
    SelectedMapId = Map->Id;
    if (IsOnUeLevel(Map->UeLevel))
    {
        OpenGarageFrom(EAtelierScreen::MapSelect);
    }
    else
    {
        SwitchToLevel(Map->UeLevel, Map->Id, Map->DefaultEventId, TEXT("free_drive"), false, TEXT("Garage"));
    }
}

void ACareerBridgeGameMode::OrbitGarageCamera(double DeltaDeg, bool bPlayCue)
{
    ManualOrbitDeg += DeltaDeg;
    if (bPlayCue)
    {
        SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
    }
}

void ACareerBridgeGameMode::DragGarageCamera(double DeltaYawDeg, double DeltaPitchDeg)
{
    ManualOrbitDeg += DeltaYawDeg;
    GaragePitchDeg = FMath::Clamp(GaragePitchDeg + DeltaPitchDeg, 6.0, 34.0);
}

void ACareerBridgeGameMode::ZoomGarageCamera(double DeltaCm)
{
    GarageOrbitDistCm = FMath::Clamp(GarageOrbitDistCm + DeltaCm, 490.0, 880.0);
}

void ACareerBridgeGameMode::SetGarageHoldOrbit(int32 Dir)
{
    GarageHoldOrbitDir = FMath::Clamp(Dir, -1, 1);
}

void ACareerBridgeGameMode::ResetGarageCamera()
{
    ManualOrbitDeg = 0.0;
    GaragePitchDeg = 13.5;
    GarageOrbitDistCm = 660.0;
    GarageHoldOrbitDir = 0;
    SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
}

FIntPoint ACareerBridgeGameMode::GetDisplayResolution() const
{
    if (WindowModeIdx == 1 && GEngine && GEngine->GameViewport)
    {
        if (const TSharedPtr<SWindow> Window = GEngine->GameViewport->GetWindow())
        {
            const FSlateRect Monitor = Window->GetFullScreenInfo();
            if (Monitor.GetSize2f().X > 0.0f && Monitor.GetSize2f().Y > 0.0f)
            {
                return FIntPoint(FMath::RoundToInt(Monitor.GetSize2f().X), FMath::RoundToInt(Monitor.GetSize2f().Y));
            }
        }
    }
    return DisplayResolutions[ResolutionIdx];
}

void ACareerBridgeGameMode::ApplyLaunchDisplayMode()
{
    FSceneViewport* Viewport = GEngine->GameViewport->GetGameViewport();
    if (!Viewport)
    {
        return;
    }

    const TCHAR* CmdLine = FCommandLine::Get();
    EWindowMode::Type Mode = Viewport->GetWindowMode();
    if (FParse::Param(CmdLine, TEXT("windowed")))
    {
        Mode = EWindowMode::Windowed;
    }
    else if (FParse::Param(CmdLine, TEXT("borderless")))
    {
        Mode = EWindowMode::WindowedFullscreen;
    }
    else if (FParse::Param(CmdLine, TEXT("fullscreen")))
    {
        Mode = EWindowMode::Fullscreen;
    }

    const bool bHasSize = PerfRequestedSize.X > 0 && PerfRequestedSize.Y > 0;
    const FIntPoint Size = bHasSize ? PerfRequestedSize : Viewport->GetSizeXY();
    if (Size.X > 0 && Size.Y > 0 && (Mode != Viewport->GetWindowMode()
        || (Mode != EWindowMode::WindowedFullscreen && Size != Viewport->GetSizeXY())))
    {
        // 无边框模式由 UE 按窗口所在显示器的物理像素确定视口和交换链尺寸。
        FSystemResolution::RequestResolutionChange(Size.X, Size.Y, Mode);
        IConsoleManager::Get().CallAllConsoleVariableSinks();
    }
}

void ACareerBridgeGameMode::SyncCurrentGraphicsFromEngine()
{
    if (bWindowModeSynced || !GEngine || !GEngine->GameViewport)
    {
        return;
    }
    if (TSharedPtr<SWindow> Win = GEngine->GameViewport->GetWindow(); Win.IsValid())
    {
        const TCHAR* CmdLine = FCommandLine::Get();
        if (bPerfBench || !UiShotScreen.IsEmpty() || DriveShotSeconds > 0.0 || ShotStation >= 0.0
            || FParse::Param(CmdLine, TEXT("borderless")))
        {
            ApplyLaunchDisplayMode();
        }
        const EWindowMode::Type Mode = Win->GetWindowMode();
        WindowModeIdx = (Mode == EWindowMode::Fullscreen) ? 2 : (Mode == EWindowMode::WindowedFullscreen ? 1 : 0);
        const FVector2D Size = Win->GetClientSizeInScreen();
        if (Size.X >= 2500.0) ResolutionIdx = Size.Y >= 1520.0 ? 4 : 3;
        else if (Size.X >= 1860.0) ResolutionIdx = 2;
        else if (Size.X >= 1540.0) ResolutionIdx = 1;
        else ResolutionIdx = 0;

        ScreenPctIdx = (bPerfBench && PerfScreenPct == 85) ? 1 : 2;
        QualityPresetIdx = 1;
        FpsLimitIdx = 2;
        if (UGameUserSettings* Settings = GEngine->GetGameUserSettings())
        {
            float SavedLimit = 0.0f;
            if (GConfig->GetFloat(TEXT("/Script/Engine.GameUserSettings"), TEXT("FrameRateLimit"), SavedLimit, GGameUserSettingsIni))
            {
                if (SavedLimit <= 0.5f) FpsLimitIdx = 3;
                else if (SavedLimit >= 110.0f) FpsLimitIdx = 2;
                else if (SavedLimit >= 80.0f) FpsLimitIdx = 1;
                else FpsLimitIdx = 0;
            }
            else
            {
                Settings->SetFrameRateLimit(120.0f);
            }

            if (!bPerfBench)
            {
                int32 ShadowQuality = 0;
                if (GConfig->GetInt(TEXT("ScalabilityGroups"), TEXT("sg.ShadowQuality"), ShadowQuality, GGameUserSettingsIni))
                {
                    QualityPresetIdx = ShadowQuality <= 1 ? 0
                        : (ShadowQuality >= 3 && Settings->GetGlobalIlluminationQuality() == 2 ? 2 : 1);
                }
                float SavedPct = 0.0f;
                if (GConfig->GetFloat(TEXT("ScalabilityGroups"), TEXT("sg.ResolutionQuality"), SavedPct, GGameUserSettingsIni)
                    && SavedPct > 1.0f)
                {
                    ScreenPctIdx = SavedPct < 80.0f ? 0 : (SavedPct < 93.0f ? 1 : 2);
                }
            }
        }
        ApplyGraphicsSettings(true);
        bWindowModeSynced = true;
        ++StateRevision;
    }
}

void ACareerBridgeGameMode::ApplyGraphicsSettings()
{
    ApplyGraphicsSettings(false);
}

void ACareerBridgeGameMode::ApplyGraphicsSettings(bool bSyncFromEngine)
{
    static const EWindowMode::Type Modes[3] = {
        EWindowMode::Windowed,
        EWindowMode::WindowedFullscreen,
        EWindowMode::Fullscreen,
    };
    static const float FpsLimits[4] = { 60.0f, 90.0f, 120.0f, 0.0f };
    const int32 QIdx = FMath::Clamp(QualityPresetIdx, 0, 2);
    const int32 BaseQ = QIdx + 1;
    const bool bLumen = QIdx == 2;
    const FCoastalGraphicsPreset& Preset = GraphicsPresets[QIdx];
    float FrameRateLimit = FpsLimits[FMath::Clamp(FpsLimitIdx, 0, 3)];

    if (UGameUserSettings* Settings = GEngine ? GEngine->GetGameUserSettings() : nullptr)
    {
        if (!bSyncFromEngine)
        {
            const EWindowMode::Type TargetMode = Modes[FMath::Clamp(WindowModeIdx, 0, 2)];
            Settings->SetFullscreenMode(TargetMode);
            Settings->SetScreenResolution(GetDisplayResolution());
            Settings->SetFrameRateLimit(FrameRateLimit);
        }
        if (bPerfBench)
        {
            Settings->SetDynamicResolutionEnabled(false);
        }
        Settings->SetShadowQuality(BaseQ);
        Settings->SetGlobalIlluminationQuality(bLumen ? 2 : 0);
        Settings->SetReflectionQuality(BaseQ);
        Settings->SetPostProcessingQuality(FMath::Min(BaseQ, 2));
        Settings->SetFoliageQuality(QIdx == 0 ? 2 : 3);
        Settings->SetVisualEffectQuality(BaseQ);
        Settings->SetShadingQuality(BaseQ);
        Settings->SetAntiAliasingQuality(FMath::Max(BaseQ, 2));
        Settings->SetViewDistanceQuality(QIdx == 0 ? 2 : 3);
        Settings->SetTextureQuality(3);
        if (bSyncFromEngine)
        {
            FrameRateLimit = Settings->GetFrameRateLimit();
            Settings->ApplyNonResolutionSettings();
        }
        else
        {
            Settings->ApplySettings(false);
        }
    }
    ApplyCoastalRuntimeCVars();
    // 流畅/均衡档在 100% 原生分辨率下采用 R11G11B10 历史缓冲并关闭高开销 Resurrection/Flickering/ReprojectionField，节省 1.0-1.3 ms GPU；高画质档保留全特性
    const int32 bUltraTsr = (QIdx == 2) ? 1 : 0;
    SetCoastalCVar(TEXT("r.TSR.History.R11G11B10"), bUltraTsr ? 0 : 1);
    SetCoastalCVar(TEXT("r.TSR.ShadingRejection.Flickering"), bUltraTsr);
    SetCoastalCVar(TEXT("r.TSR.Resurrection"), bUltraTsr);
    SetCoastalCVar(TEXT("r.TSR.ReprojectionField"), bUltraTsr);
    SetCoastalCVar(TEXT("r.TSR.History.SampleCount"), QIdx == 0 ? 4 : (QIdx == 1 ? 6 : 8));
    if (!IsRunningRHIInDedicatedThread())
    {
        // UE registers this setting as a command rather than a variable.
        if (IConsoleObject* Object = IConsoleManager::Get().FindConsoleObject(TEXT("r.RHIThread.Enable")))
        {
            if (IConsoleCommand* Command = Object->AsCommand())
            {
                Command->Execute({TEXT("1")}, GetWorld(), *GLog);
            }
        }
    }

    SetCoastalCVar(TEXT("r.ScreenPercentage"), bPerfBench ? PerfScreenPct : ScreenPcts[FMath::Clamp(ScreenPctIdx, 0, 2)]);
    CachedUserFpsLimit = FrameRateLimit;
    if (!bBackgroundThrottled)
    {
        SetCoastalCVar(TEXT("t.MaxFPS"), FrameRateLimit);
    }
    SetCoastalCVar(TEXT("r.Lumen.DiffuseIndirect.Allow"), bLumen ? 1 : 0);
    SetCoastalCVar(TEXT("r.AmbientOcclusionLevels"), QIdx == 2 ? 2 : 1);
    SetCoastalCVar(TEXT("r.Lumen.DiffuseIndirect.AsyncCompute"), 1);
    SetCoastalCVar(TEXT("r.Lumen.ScreenProbeGather.DownsampleFactor"), 32);
    SetCoastalCVar(TEXT("r.Lumen.ScreenProbeGather.ScreenTraces.HZBTraversal.FullResDepth"), 0);
    SetCoastalCVar(TEXT("r.LumenScene.DirectLighting.UpdateFactor"), bLumen ? 1 : 32);
    SetCoastalCVar(TEXT("r.LumenScene.Radiosity.UpdateFactor"), bLumen ? 1 : 64);
    SetCoastalCVar(TEXT("r.LumenScene.SurfaceCache.CardCaptureRefreshFraction"), 0.05f);
    SetCoastalCVar(TEXT("r.SSR.Quality"), BaseQ);
    SetCoastalCVar(TEXT("r.SSR.HalfResSceneColor"), Preset.SsrHalfRes);
    SetCoastalCVar(TEXT("r.Shadow.CSM.MaxCascades"), Preset.Cascades);
    SetCoastalCVar(TEXT("r.Shadow.MaxResolution"), Preset.ShadowResolution);
    SetCoastalCVar(TEXT("r.Shadow.MaxCSMResolution"), Preset.ShadowResolution);
    SetCoastalCVar(TEXT("r.Shadow.DistanceScale"), Preset.ShadowDistanceScale);
    SetCoastalCVar(TEXT("r.Shadow.RadiusThreshold"), Preset.ShadowRadiusThreshold);
    SetCoastalCVar(TEXT("r.VolumetricCloud.ViewRaySampleMaxCount"), Preset.CloudSamples);
    if (UVolumetricCloudComponent* CloudComp = ActiveVolumetricCloud.Get())
    {
        CloudComp->SetViewSampleCountScale(QIdx == 0 ? 0.85f : (QIdx == 1 ? 1.00f : 1.25f));
    }
    SetCoastalCVar(TEXT("r.Nanite.MaxPixelsPerEdge"), Preset.NanitePixelsPerEdge);
    SetCoastalCVar(TEXT("r.ViewDistanceScale"), QIdx == 0 ? 1.10f : (QIdx == 1 ? 1.35f : 1.85f));
    SetCoastalCVar(TEXT("r.StaticMeshLODDistanceScale"), QIdx == 0 ? 1.00f : (QIdx == 1 ? 0.75f : 0.40f));
    SetCoastalCVar(TEXT("foliage.LODDistanceScale"), QIdx == 0 ? 1.2f : (QIdx == 1 ? 1.5f : 2.5f));
    SetCoastalCVar(TEXT("foliage.DensityScale"), 1.0f);
    SetCoastalCVar(TEXT("grass.DensityScale"), 1.0f);
    SetCoastalCVar(TEXT("r.BloomQuality"), BaseQ);
    SetCoastalCVar(TEXT("r.MipMapLODBias"), QIdx == 0 ? 0.0f : -0.65f);
    SetCoastalCVar(TEXT("r.MaxAnisotropy"), Preset.Anisotropy);

    ApplyReflectionPostProcess();
    ApplySunShadowPreset(ActiveSunLight);
    for (const auto& Sky : CalibratedSkyLights)
    {
        if (USkyLightComponent* SkyComp = Sky.Key.Get())
        {
            SkyComp->SetIntensity(FMath::Clamp(Sky.Value * (bLumen ? 1.0f : 1.08f), 1.2f, 7.5f));
        }
    }
    if (!bSyncFromEngine)
    {
        SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
        ++StateRevision;
    }
}

void ACareerBridgeGameMode::ApplyReflectionPostProcess()
{
    if (UCameraComponent* Camera = ChaseCamera ? ChaseCamera->GetCameraComponent() : nullptr)
    {
        FPostProcessSettings& PP = Camera->PostProcessSettings;
        PP.bOverride_ScreenSpaceReflectionIntensity = true;
        PP.ScreenSpaceReflectionIntensity = 100.0f;
        PP.bOverride_ScreenSpaceReflectionQuality = true;
        PP.ScreenSpaceReflectionQuality = GraphicsPresets[FMath::Clamp(QualityPresetIdx, 0, 2)].SsrPostProcessQuality;
        PP.bOverride_ScreenSpaceReflectionMaxRoughness = true;
        PP.ScreenSpaceReflectionMaxRoughness = 0.28f;
    }
}

void ACareerBridgeGameMode::ApplySunShadowPreset(ADirectionalLight* Sun)
{
    if (UDirectionalLightComponent* SunComp = Sun ? Cast<UDirectionalLightComponent>(Sun->GetLightComponent()) : nullptr)
    {
        const FCoastalGraphicsPreset& Preset = GraphicsPresets[FMath::Clamp(QualityPresetIdx, 0, 2)];
        SunComp->SetDynamicShadowCascades(Preset.Cascades);
        SunComp->SetDynamicShadowDistanceMovableLight(Preset.ShadowDistance);
    }
}

void ACareerBridgeGameMode::StepQualityPreset(int32 Delta)
{
    QualityPresetIdx = WrapIndex(QualityPresetIdx, Delta, 3);
    ApplyGraphicsSettings();
}

void ACareerBridgeGameMode::StepWindowMode(int32 Delta)
{
    WindowModeIdx = WrapIndex(WindowModeIdx, Delta, 3);
    ApplyGraphicsSettings();
}

void ACareerBridgeGameMode::StepResolution(int32 Delta)
{
    if (WindowModeIdx != 1)
    {
        ResolutionIdx = WrapIndex(ResolutionIdx, Delta, UE_ARRAY_COUNT(DisplayResolutions));
        ApplyGraphicsSettings();
    }
}

void ACareerBridgeGameMode::StepScreenPercentage(int32 Delta)
{
    ScreenPctIdx = WrapIndex(ScreenPctIdx, Delta, 3);
    if (UGameUserSettings* Settings = GEngine ? GEngine->GetGameUserSettings() : nullptr)
    {
        Settings->ScalabilityQuality.ResolutionQuality = float(ScreenPcts[ScreenPctIdx]);
    }
    ApplyGraphicsSettings();
}

void ACareerBridgeGameMode::StepFpsLimit(int32 Delta)
{
    FpsLimitIdx = WrapIndex(FpsLimitIdx, Delta, 4);
    ApplyGraphicsSettings();
}

void ACareerBridgeGameMode::StepBaseFov(int32 Delta)
{
    const int32 NextFov = FMath::Clamp(BaseFovDeg + Delta, 60, 82);
    if (NextFov == BaseFovDeg)
    {
        return;
    }
    BaseFovDeg = NextFov;
    SendJsonCommand(FString::Printf(TEXT("{\"op\":\"set_gameplay\",\"fov\":%d,\"dynamic_fov\":%s}"),
        BaseFovDeg, bDynamicFov ? TEXT("true") : TEXT("false")));
    ++StateRevision;
}

void ACareerBridgeGameMode::ToggleDynamicFov()
{
    bDynamicFov = !bDynamicFov;
    SendJsonCommand(FString::Printf(TEXT("{\"op\":\"set_gameplay\",\"fov\":%d,\"dynamic_fov\":%s}"),
        BaseFovDeg, bDynamicFov ? TEXT("true") : TEXT("false")));
    ++StateRevision;
}

void ACareerBridgeGameMode::CycleCameraMode(int32 Delta)
{
    CameraModeIdx = ((CameraModeIdx + Delta) % 4 + 4) % 4;
    bCamInitialized = false;
    bPendingCameraCutThisFrame = true;
    bDriverCam = (CameraModeIdx == 3);
    if (GConfig)
    {
        GConfig->SetInt(TEXT("/Script/CoastalCareerUE.CoastalSettings"), TEXT("CameraModeIdx"), CameraModeIdx, GGameUserSettingsIni);
        GConfig->Flush(false, GGameUserSettingsIni);
    }
    SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
    ++StateRevision;
}

FString ACareerBridgeGameMode::GetCameraModeLabel() const
{
    static const TCHAR* Labels[4] = {
        TEXT("标准追车"),
        TEXT("远景追车"),
        TEXT("宽广远景"),
        TEXT("驾驶舱视角"),
    };
    return FString(Labels[FMath::Clamp(CameraModeIdx, 0, 3)]);
}

void ACareerBridgeGameMode::AdjustGamepadDeadzone(int32 Delta)
{
    GamepadDeadzone = FMath::Clamp(FMath::RoundToDouble((GamepadDeadzone + Delta * 0.02) * 100.0) / 100.0, 0.0, 0.30);
    if (GConfig)
    {
        GConfig->SetDouble(TEXT("/Script/CoastalCareerUE.CoastalSettings"), TEXT("GamepadDeadzone"), GamepadDeadzone, GGameUserSettingsIni);
        GConfig->Flush(false, GGameUserSettingsIni);
    }
    SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
    ++StateRevision;
}

void ACareerBridgeGameMode::AdjustGamepadSteerExponent(int32 Delta)
{
    GamepadSteerExponent = FMath::Clamp(FMath::RoundToDouble((GamepadSteerExponent + Delta * 0.1) * 10.0) / 10.0, 1.0, 2.5);
    if (GConfig)
    {
        GConfig->SetDouble(TEXT("/Script/CoastalCareerUE.CoastalSettings"), TEXT("GamepadSteerExponent"), GamepadSteerExponent, GGameUserSettingsIni);
        GConfig->Flush(false, GGameUserSettingsIni);
    }
    SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
    ++StateRevision;
}

void ACareerBridgeGameMode::LoadSplineFallback()
{
    SplinePts.Reset();
    const FString LevelShort = !ActiveSplineName.IsEmpty() ? ActiveSplineName : CurrentUeLevelShortName();
    const FString MapUnder = ActiveMapId.Replace(TEXT("-"), TEXT("_"));

    TArray<FString> CandidatePaths;
    CandidatePaths.Add(FPaths::ProjectContentDir() / FString::Printf(TEXT("Data/splines/%s.csv"), *LevelShort));
    CandidatePaths.Add(FPaths::ProjectDir() / FString::Printf(TEXT("Import/Maps/%s/spline.csv"), *LevelShort));
    CandidatePaths.Add(FPaths::ProjectContentDir() / FString::Printf(TEXT("Data/splines/%s.csv"), *ActiveMapId));
    CandidatePaths.Add(FPaths::ProjectContentDir() / FString::Printf(TEXT("Data/%s_spline.csv"), *MapUnder));
    CandidatePaths.Add(FPaths::ProjectContentDir() / TEXT("Data/coast_club_spline.csv"));
    CandidatePaths.Add(FPaths::ProjectDir() / TEXT("Import/coast_club_spline.csv"));

    FString ChosenPath;
    for (const FString& Cand : CandidatePaths)
    {
        if (FPaths::FileExists(Cand))
        {
            ChosenPath = Cand;
            break;
        }
    }
    if (ChosenPath.IsEmpty())
    {
        UE_LOG(LogTemp, Warning, TEXT("No spline CSV found for level %s"), *LevelShort);
        return;
    }

    TArray<FString> Lines;
    if (!FFileHelper::LoadFileToStringArray(Lines, *ChosenPath))
    {
        return;
    }
    for (const FString& Line : Lines)
    {
        TArray<FString> Cols;
        Line.ParseIntoArray(Cols, TEXT(","));
        if (Cols.Num() < 4 || Cols[0].StartsWith(TEXT("s")) || Cols[0].StartsWith(TEXT("S")))
        {
            continue;
        }
        FCoastSplinePoint Pt;
        Pt.StationM = FCString::Atod(*Cols[0]);
        Pt.PosCm = CdToUeLocation(FCString::Atod(*Cols[1]), FCString::Atod(*Cols[2]), FCString::Atod(*Cols[3]));
        Pt.YawDeg = CdHeadingToUeYaw(Cols.Num() >= 5 ? FCString::Atod(*Cols[4]) : 0.0);
        SplinePts.Add(Pt);
    }
    UE_LOG(LogTemp, Log, TEXT("Loaded %d spline points for %s from %s"), SplinePts.Num(), *LevelShort, *ChosenPath);
}

FCoastSplinePoint ACareerBridgeGameMode::SampleSpline(double StationM, double LateralM) const
{
    FCoastSplinePoint Out;
    Out.StationM = StationM;
    if (SplinePts.Num() < 2)
    {
        Out.PosCm = FVector(StationM * 100.0, LateralM * 100.0, 0.0);
        return Out;
    }

    const double FirstS = SplinePts[0].StationM;
    const double LastS = SplinePts.Last().StationM;
    double TargetS = StationM;
    const bool bClosed = IsClosedLoopMap() && LastS > FirstS + 10.0;
    double LoopSpan = LastS - FirstS;
    if (bClosed)
    {
        const double SegStep = FMath::Max(0.1, SplinePts[1].StationM - SplinePts[0].StationM);
        LoopSpan = (LastS - FirstS) + SegStep;
        TargetS = FirstS + FMath::Fmod(FMath::Fmod(StationM - FirstS, LoopSpan) + LoopSpan, LoopSpan);
    }
    else
    {
        TargetS = FMath::Clamp(StationM, FirstS, LastS);
    }

    int32 IdxA = 0;
    int32 IdxB = 1;
    double Alpha = 0.0;
    if (bClosed && TargetS >= LastS)
    {
        IdxA = SplinePts.Num() - 1;
        IdxB = 0;
        const double CloseSeg = FMath::Max(1e-5, LoopSpan - (LastS - FirstS));
        Alpha = FMath::Clamp((TargetS - LastS) / CloseSeg, 0.0, 1.0);
    }
    else
    {
        // 二分查找所属路段（支持任意起始 s 与任意步长，不再假设 s 从 0 开始按 1m 均匀分布）
        int32 Lo = 0;
        int32 Hi = SplinePts.Num() - 1;
        while (Hi - Lo > 1)
        {
            const int32 Mid = (Lo + Hi) / 2;
            if (SplinePts[Mid].StationM <= TargetS)
            {
                Lo = Mid;
            }
            else
            {
                Hi = Mid;
            }
        }
        IdxA = Lo;
        IdxB = Hi;
        const double SegLen = FMath::Max(1e-5, SplinePts[IdxB].StationM - SplinePts[IdxA].StationM);
        Alpha = FMath::Clamp((TargetS - SplinePts[IdxA].StationM) / SegLen, 0.0, 1.0);
    }

    const FCoastSplinePoint& A = SplinePts[IdxA];
    const FCoastSplinePoint& B = SplinePts[IdxB];
    Out.PosCm = FMath::Lerp(A.PosCm, B.PosCm, Alpha);
    const FVector Delta = B.PosCm - A.PosCm;
    if (Delta.SizeSquared2D() > 1.0)
    {
        const FVector Dir = Delta.GetSafeNormal2D();
        Out.YawDeg = FMath::RadiansToDegrees(FMath::Atan2(Dir.Y, Dir.X));
        const FVector Right(-Dir.Y, Dir.X, 0.0);
        Out.PosCm += Right * (LateralM * 100.0);
    }
    else
    {
        Out.YawDeg = A.YawDeg;
    }
    return Out;
}

double ACareerBridgeGameMode::GetHudRoadStation() const
{
    if (ShotStation >= 0.0)
    {
        return ShotStation;
    }
    if (!bEndlessTilesActive)
    {
        return RunMode == TEXT("career") ? CareerStartProgressM + CarProgressM : CarProgressM;
    }

    // 复位会保留累计里程。由世界坐标反求当前桩号，瓦片重锚与复位后仍对齐。
    const FVector World = GetHudCarWorldPosition();
    double StationM = World.X / 100.0;
    if (bEndlessAmberMode && TileAdvanceM > 1.0)
    {
        StationM *= CELL_LENGTH_M / TileAdvanceM;
        for (int32 Step = 0; Step < 2; ++Step)
        {
            const FCoastSplinePoint Center = SampleEndlessAnalytical(StationM, 0.0);
            const FVector Tangent = FRotator(0.0, Center.YawDeg, 0.0).Vector();
            StationM += FVector::DotProduct(World - Center.PosCm, Tangent) / 100.0;
        }
    }
    return StationM;
}

double ACareerBridgeGameMode::GetHudFinishStation() const
{
    if (RunMode == TEXT("career"))
    {
        return CareerStartProgressM + GoalDistanceM;
    }
    if (ActiveMapId == TEXT("coastal-loop") && SplinePts.Num() >= 2)
    {
        return SplinePts.Last().StationM;
    }
    return GoalDistanceM;
}

void ACareerBridgeGameMode::ApplyDefaultEventSpec(const FString& EventId)
{
    if (EventId.IsEmpty())
    {
        return;
    }
    FString CanonicalId = EventId;
    if (CanonicalId == TEXT("first-drive")) CanonicalId = TEXT("coast-first-drive");
    else if (CanonicalId == TEXT("slalom")) CanonicalId = TEXT("coast-slalom");
    else if (CanonicalId == TEXT("coast-sprint")) CanonicalId = TEXT("coast-express");
    else if (CanonicalId == TEXT("ridge-run")) CanonicalId = TEXT("touge-climb");
    else if (CanonicalId == TEXT("coastal-cup")) CanonicalId = TEXT("trilogy-final-cup");

    ActiveEventId = CanonicalId;
    ActiveEventGates.Reset();
    ActiveGateHalfWidthM = 2.6;
    CareerStartProgressM = DefaultStartStationM();
    CareerGateMask = 0;
    CareerParkingSignedErrM = -9999.0;
    CareerStoppingPct = 0.0f;

    if (CanonicalId == TEXT("coast-first-drive"))
    {
        EventName = TEXT("海岸初驶");
        EventKind = TEXT("sprint");
        GoalDistanceM = 600.0;
        GoldTargetS = 26.0;
        SilverTargetS = 36.0;
        CareerStartProgressM = 8.0;
        EventGoal = TEXT("在樱风初晴的海滨长廊冲过 600 m 终点");
        EventTip = TEXT("平稳给油提速，沿三车道海滨长廊顺着弯势保持流畅走线。");
    }
    else if (CanonicalId == TEXT("coast-slalom"))
    {
        EventName = TEXT("海风绕桩");
        EventKind = TEXT("slalom");
        GoalDistanceM = 490.0;
        GoldTargetS = 38.0;
        SilverTargetS = 0.0;
        CareerStartProgressM = 8.0;
        EventGoal = TEXT("在烈日艳阳下连续穿过 5 道海滨绕桩门");
        EventTip = TEXT("提前看清下一道门左右偏置，入桩前轻收油门控稳车头指向。");
        ActiveEventGates = {
            FVector2D(150.0, -3.4),
            FVector2D(235.0,  3.4),
            FVector2D(320.0, -3.4),
            FVector2D(405.0,  3.4),
            FVector2D(490.0,  0.0),
        };
    }
    else if (CanonicalId == TEXT("coast-express"))
    {
        EventName = TEXT("山海夕阳疾驰");
        EventKind = TEXT("sprint");
        GoalDistanceM = 2500.0;
        GoldTargetS = 78.0;
        SilverTargetS = 96.0;
        CareerStartProgressM = 8.0;
        EventGoal = TEXT("在熔金夕阳 12 车流中完成 2.5 km 高速穿梭");
        EventTip = TEXT("夕阳低角强光下留意前车刹车灯，利用三车道提前预判变道超车。");
    }
    else if (CanonicalId == TEXT("touge-climb"))
    {
        EventName = TEXT("绝壁盘山爬坡");
        EventKind = TEXT("sprint");
        GoalDistanceM = 1800.0;
        GoldTargetS = 84.0;
        SilverTargetS = 104.0;
        CareerStartProgressM = 0.0;
        EventGoal = TEXT("从溪谷起跑，征服 10% 陡坡与双明洞冲上 150 m 云海山脊");
        EventTip = TEXT("持续上坡保持充沛转速，借助弯道超高稳稳切入明洞出口弯心。");
    }
    else if (CanonicalId == TEXT("touge-hairpin"))
    {
        EventName = TEXT("五连发卡下山");
        EventKind = TEXT("sprint");
        GoalDistanceM = 1550.0;
        GoldTargetS = 74.0;
        SilverTargetS = 92.0;
        CareerStartProgressM = 2150.0;
        EventGoal = TEXT("自云海山脊发车，精准攻克五连发卡弯极限下山段");
        EventTip = TEXT("下坡重心前移显著，务必在直道末端完成重刹，切勿带重刹硬掰发卡弯。");
    }
    else if (CanonicalId == TEXT("touge-storm-lap"))
    {
        EventName = TEXT("骤雨盘山整圈");
        EventKind = TEXT("sprint");
        GoalDistanceM = 4140.0;
        GoldTargetS = 175.0;
        SilverTargetS = 205.0;
        CareerStartProgressM = 0.0;
        EventGoal = TEXT("在电闪雷鸣暴雨湿路（μ 0.74）完成 4.14 km 盘山绝壁整圈");
        EventTip = TEXT("湿滑山道制动距离拉长约 30%，按 L 确认远近光灯照明，柔和给油防后轮打滑。");
    }
    else if (CanonicalId == TEXT("metro-rush"))
    {
        EventName = TEXT("立交极速穿行");
        EventKind = TEXT("sprint");
        GoalDistanceM = 2400.0;
        GoldTargetS = 88.0;
        SilverTargetS = 108.0;
        CareerStartProgressM = 1350.0;
        EventGoal = TEXT("穿梭 12 车流征服双层螺旋立体立交与港湾斜拉大桥");
        EventTip = TEXT("高架螺旋匝道带有超高坡度，切忌盲目贴护栏外线，留意汇流慢车。");
    }
    else if (CanonicalId == TEXT("metro-night-rain"))
    {
        EventName = TEXT("霓虹夜幕环线");
        EventKind = TEXT("sprint");
        GoalDistanceM = 5900.0;
        GoldTargetS = 195.0;
        SilverTargetS = 235.0;
        CareerStartProgressM = 0.0;
        EventGoal = TEXT("在璀璨夜幕下完成 5.9 km 商业街 + 隧道 + 立体立交 + 跨海桥整圈");
        EventTip = TEXT("进出隧道与高架立交时善用三车道视野，保持高速节拍一气呵成。");
    }
    else if (CanonicalId == TEXT("trilogy-final-cup"))
    {
        EventName = TEXT("三境巅峰杯");
        EventKind = TEXT("sprint");
        GoalDistanceM = 5900.0;
        GoldTargetS = 202.0;
        SilverTargetS = 240.0;
        CareerStartProgressM = 0.0;
        EventGoal = TEXT("在四季天时流转与 18 车繁忙车流中夺取都会终极杯冠军");
        EventTip = TEXT("高密度车流叠加实时天时变幻，遇降雨及时微调刹车点，稳中求快冲线。");
    }
    else if (CanonicalId == TEXT("parking"))
    {
        EventName = TEXT("稳稳停下");
        EventKind = TEXT("parking");
        GoalDistanceM = 200.0;
        GoldTargetS = 3.0;
        SilverTargetS = 10.0;
        CareerStartProgressM = 8.0;
        EventGoal = TEXT("在200米停车区停稳");
    }
}

int32 ACareerBridgeGameMode::GetCareerGateState(int32 Index) const
{
    if (Index < 0 || Index >= 8)
    {
        return 0;
    }
    return (CareerGateMask >> (Index * 2)) & 0x3;
}

int32 ACareerBridgeGameMode::GetCareerGatesPassedCount() const
{
    int32 Count = 0;
    const int32 Total = FMath::Min(ActiveEventGates.Num(), 8);
    for (int32 i = 0; i < Total; ++i)
    {
        if (GetCareerGateState(i) == 1)
        {
            ++Count;
        }
    }
    return Count;
}

bool ACareerBridgeGameMode::ProjectWorldToViewportNorm(const FVector& WorldPosCm, float AspectRatio, FVector2f& OutNormXY) const
{
    if (!ChaseCamera)
    {
        return false;
    }
    const UCameraComponent* Cam = ChaseCamera->GetCameraComponent();
    if (!Cam)
    {
        return false;
    }
    const FVector CamLoc = ChaseCamera->GetActorLocation();
    const FRotationMatrix Basis(ChaseCamera->GetActorRotation());
    const FVector Fwd = Basis.GetUnitAxis(EAxis::X);
    const FVector Right = Basis.GetUnitAxis(EAxis::Y);
    const FVector Up = Basis.GetUnitAxis(EAxis::Z);

    const FVector Delta = WorldPosCm - CamLoc;
    const double Depth = FVector::DotProduct(Delta, Fwd);
    if (Depth < 150.0)
    {
        return false;
    }
    const double TanHalfX = FMath::Tan(FMath::DegreesToRadians(Cam->FieldOfView * 0.5));
    const double SafeAspect = FMath::Max(0.5, double(AspectRatio));
    const double TanHalfY = TanHalfX / SafeAspect;

    const double NdcX = FVector::DotProduct(Delta, Right) / (Depth * TanHalfX);
    const double NdcY = FVector::DotProduct(Delta, Up) / (Depth * TanHalfY);
    if (NdcX < -1.08 || NdcX > 1.08 || NdcY < -1.08 || NdcY > 1.08)
    {
        return false;
    }
    OutNormXY = FVector2f(float(0.5 + 0.5 * NdcX), float(0.5 - 0.5 * NdcY));
    return true;
}

FCoastSplinePoint ACareerBridgeGameMode::SampleRoadForMarker(double StationM, double LateralM, double& OutPitchDeg) const
{
    const bool bUseEndless = bEndlessTilesActive;
    FCoastSplinePoint Pt = bUseEndless
        ? SampleEndlessAnalytical(StationM, LateralM)
        : SampleSpline(StationM, LateralM);
    const FCoastSplinePoint PrevPt = bUseEndless
        ? SampleEndlessAnalytical(StationM - 2.0, LateralM)
        : SampleSpline(StationM - 2.0, LateralM);
    const FCoastSplinePoint NextPt = bUseEndless
        ? SampleEndlessAnalytical(StationM + 2.0, LateralM)
        : SampleSpline(StationM + 2.0, LateralM);
    const FVector Span = NextPt.PosCm - PrevPt.PosCm;
    const double Horiz = FMath::Max(1.0, double(Span.Size2D()));
    OutPitchDeg = FMath::RadiansToDegrees(FMath::Atan2(double(Span.Z), Horiz));
    if (bEndlessTilesActive && TileAdvanceM > 1.0)
    {
        Pt.PosCm.X -= CellShiftCm;
    }
    return Pt;
}

void ACareerBridgeGameMode::UpdateCareerMarkers()
{
    CareerWorldCallouts.Reset();
    const bool bShowMarkers = (RunMode == TEXT("career"))
        && (RacePhaseCode == 1 || RacePhaseCode == 2 || RacePhaseCode == 3 || ShotStation >= 0.0);

    if (!bShowMarkers || !MarkerCubeMesh || !MarkerCylinderMesh || !MarkerBaseMat)
    {
        if (bAnyCareerMarkerVisible)
        {
            for (UStaticMeshComponent* Comp : CareerMarkerComps)
            {
                if (Comp && Comp->IsVisible())
                {
                    Comp->SetVisibility(false, false);
                }
            }
            bAnyCareerMarkerVisible = false;
        }
        return;
    }
    bAnyCareerMarkerVisible = true;

    if (!CareerMarkerRoot)
    {
        FActorSpawnParameters Params;
        Params.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
        CareerMarkerRoot = GetWorld()->SpawnActor<AActor>(AActor::StaticClass(), FVector::ZeroVector, FRotator::ZeroRotator, Params);
        if (CareerMarkerRoot)
        {
            USceneComponent* RootScene = NewObject<USceneComponent>(CareerMarkerRoot, TEXT("CareerMarkerRootComp"));
            RootScene->SetMobility(EComponentMobility::Movable);
            CareerMarkerRoot->SetRootComponent(RootScene);
            RootScene->RegisterComponent();
        }
    }
    if (!CareerMarkerRoot)
    {
        return;
    }

    static const FName LampColorName(TEXT("LampColor"));
    static const FName LampGainName(TEXT("LampGain"));
    static const FName LensTintName(TEXT("LensTint"));
    int32 UsedCount = 0;
    auto AcquirePiece = [&](bool bCylinder, const FVector& LocCm, const FRotator& Rot, const FVector& SizeCm,
                            const FLinearColor& Color, float Gain, const FLinearColor& BaseTint)
    {
        UStaticMesh* DesiredMesh = bCylinder ? MarkerCylinderMesh.Get() : MarkerCubeMesh.Get();
        UStaticMeshComponent* Comp = nullptr;
        UMaterialInstanceDynamic* Mid = nullptr;
        const int32 SlotIdx = UsedCount;
        if (SlotIdx < CareerMarkerComps.Num())
        {
            Comp = CareerMarkerComps[SlotIdx];
            Mid = CareerMarkerMIDs[SlotIdx];
        }
        else
        {
            Comp = NewObject<UStaticMeshComponent>(CareerMarkerRoot);
            Comp->SetMobility(EComponentMobility::Movable);
            Comp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
            Comp->SetCastShadow(false);
            Comp->bAffectDynamicIndirectLighting = false;
            Comp->bAffectDistanceFieldLighting = false;
            Comp->SetCanEverAffectNavigation(false);
            Comp->bReceivesDecals = false;
            Comp->SetupAttachment(CareerMarkerRoot->GetRootComponent());
            Comp->RegisterComponent();
            Mid = UMaterialInstanceDynamic::Create(MarkerBaseMat, CareerMarkerRoot);
            Comp->SetMaterial(0, Mid);
            CareerMarkerComps.Add(Comp);
            CareerMarkerMIDs.Add(Mid);
            CareerMarkerCache.AddDefaulted();
        }
        ++UsedCount;
        if (!Comp || !Mid)
        {
            return;
        }
        if (!CareerMarkerCache.IsValidIndex(SlotIdx))
        {
            CareerMarkerCache.SetNum(SlotIdx + 1);
        }
        FCareerMarkerSlotCache& Cache = CareerMarkerCache[SlotIdx];
        if (Comp->GetStaticMesh() != DesiredMesh)
        {
            Comp->SetStaticMesh(DesiredMesh);
            Comp->SetMaterial(0, Mid);
            Cache.bValid = false;
        }
        const FVector TargetScale = SizeCm / 100.0;
        if (!Cache.bValid
            || FVector::DistSquared(Cache.LocCm, LocCm) > 0.25
            || !Cache.Rot.Equals(Rot, 0.02f))
        {
            Comp->SetWorldLocationAndRotation(LocCm, Rot, false, nullptr, ETeleportType::TeleportPhysics);
            Cache.LocCm = LocCm;
            Cache.Rot = Rot;
        }
        if (!Cache.bValid || FVector::DistSquared(Cache.Scale, TargetScale) > 1e-6)
        {
            Comp->SetWorldScale3D(TargetScale);
            Cache.Scale = TargetScale;
        }
        if (!Cache.bValid || !Cache.Color.Equals(Color, 0.002f))
        {
            Mid->SetVectorParameterValue(LampColorName, Color);
            Cache.Color = Color;
        }
        if (!Cache.bValid || !FMath::IsNearlyEqual(Cache.Gain, Gain, 0.005f))
        {
            Mid->SetScalarParameterValue(LampGainName, Gain);
            Cache.Gain = Gain;
        }
        if (!Cache.bValid || !Cache.BaseTint.Equals(BaseTint, 0.002f))
        {
            Mid->SetVectorParameterValue(LensTintName, BaseTint);
            Cache.BaseTint = BaseTint;
        }
        Cache.bValid = true;
        if (!Comp->IsVisible())
        {
            Comp->SetVisibility(true, false);
        }
    };

    // 统一落日工坊色板（线性空间，配合 M_Veh_DynLens 曝光不变发光）
    const FLinearColor ColAmber(1.0f, 0.56f, 0.08f, 1.0f);
    const FLinearColor ColGold(1.0f, 0.74f, 0.14f, 1.0f);
    const FLinearColor ColCyan(0.10f, 0.76f, 0.94f, 1.0f);
    const FLinearColor ColSilver(0.84f, 0.90f, 0.96f, 1.0f);
    const FLinearColor ColWhite(0.98f, 0.97f, 0.94f, 1.0f);
    const FLinearColor ColGreen(0.10f, 0.88f, 0.36f, 1.0f);
    const FLinearColor ColRed(0.98f, 0.16f, 0.10f, 1.0f);
    const FLinearColor ColDark(0.06f, 0.07f, 0.09f, 1.0f);

    const double StartS = CareerStartProgressM;
    const double CurRelDist = CarProgressM;

    if (EventKind == TEXT("parking"))
    {
        const double TargetRel = GoalDistanceM; // 200 m
        const double CenterS = StartS + TargetRel;
        const double SignedErr = (CareerParkingSignedErrM > -9000.0) ? CareerParkingSignedErrM : (CurRelDist - TargetRel);
        const double AbsErr = FMath::Abs(SignedErr);
        const bool bInOuter = AbsErr <= 20.0;
        const bool bInSilver = AbsErr <= 10.0;
        const bool bInGold = AbsErr <= 3.0;
        const bool bOvershot = SignedErr > 20.0;

        // 1) 提前制动参考提示（距中心 100 m 与 50 m）
        for (const double PreDist : { 100.0, 50.0 })
        {
            if (TargetRel > PreDist + 20.0)
            {
                const double PreRel = TargetRel - PreDist;
                double PitchDeg = 0.0;
                const FCoastSplinePoint Pt = SampleRoadForMarker(StartS + PreRel, 0.0, PitchDeg);
                const FRotator RoadRot(PitchDeg, Pt.YawDeg, 0.0);
                const FVector Right = FRotator(0.0, Pt.YawDeg + 90.0, 0.0).Vector();
                // 两侧路边短提示条 + 低矮琥珀示宽桩（不遮挡视线）
                for (double Side : { -1.0, 1.0 })
                {
                    AcquirePiece(false, Pt.PosCm + Right * (Side * 580.0) + FVector(0, 0, 3.0), RoadRot,
                        FVector(42.0, 140.0, 3.0), ColAmber, 1.10f, ColAmber * 0.45f);
                    AcquirePiece(true, Pt.PosCm + Right * (Side * 695.0) + FVector(0, 0, 72.0), FRotator(0.0, Pt.YawDeg, 0.0),
                        FVector(22.0, 22.0, 144.0), ColAmber, 1.15f, ColDark);
                }
                const double AheadM = PreRel - CurRelDist;
                if (AheadM > 10.0 && AheadM < 130.0)
                {
                    FCareerWorldCallout Cue;
                    Cue.WorldPosCm = Pt.PosCm + FVector(0, 0, 250.0);
                    Cue.Title = (PreDist >= 90.0) ? TEXT("前方 100 m 停车区") : TEXT("前方 50 m · 减速进区");
                    Cue.Subtitle = FString::Printf(TEXT("距此 %.0f m"), AheadM);
                    Cue.AccentColor = ColAmber;
                    Cue.DistanceAheadM = AheadM;
                    Cue.bPrimary = false;
                    CareerWorldCallouts.Add(MoveTemp(Cue));
                }
            }
        }

        // 2) 外框一星停车区（±20 m = 40 m 长 × 13.0 m 宽）
        {
            double PitchDeg = 0.0;
            const FCoastSplinePoint CenterPt = SampleRoadForMarker(CenterS, 0.0, PitchDeg);
            const FRotator RoadRot(PitchDeg, CenterPt.YawDeg, 0.0);
            const FVector Fwd = FRotator(PitchDeg, CenterPt.YawDeg, 0.0).Vector();
            const FVector Right = FRotator(0.0, CenterPt.YawDeg + 90.0, 0.0).Vector();

            const FLinearColor OuterCol = bOvershot ? ColRed : (bInOuter ? ColGreen : ColCyan);
            const float OuterGain = bInOuter ? 1.35f : 1.05f;
            // 左右外边线（40 m）
            for (double Side : { -1.0, 1.0 })
            {
                AcquirePiece(false, CenterPt.PosCm + Right * (Side * 642.0) + FVector(0, 0, 3.0), RoadRot,
                    FVector(4000.0, 26.0, 3.0), OuterCol, OuterGain, OuterCol * 0.45f);
            }
            // 前后外端线（-20 m 与 +20 m）+ 4 根角桩
            for (double EndOff : { -2000.0, 2000.0 })
            {
                const FVector EndPos = CenterPt.PosCm + Fwd * EndOff;
                AcquirePiece(false, EndPos + FVector(0, 0, 3.2), RoadRot,
                    FVector(45.0, 1290.0, 3.0), OuterCol, OuterGain, OuterCol * 0.45f);
                for (double Side : { -1.0, 1.0 })
                {
                    AcquirePiece(true, EndPos + Right * (Side * 685.0) + FVector(0, 0, 80.0), FRotator(0.0, CenterPt.YawDeg, 0.0),
                        FVector(24.0, 24.0, 160.0), OuterCol, 1.25f, ColDark);
                }
            }

            // 3) 二星银区（±10 m）
            const FLinearColor SilverCol = bInSilver ? ColGreen : ColSilver;
            for (double MidOff : { -1000.0, 1000.0 })
            {
                AcquirePiece(false, CenterPt.PosCm + Fwd * MidOff + FVector(0, 0, 3.6), RoadRot,
                    FVector(36.0, 1270.0, 3.0), SilverCol, 1.15f, SilverCol * 0.5f);
            }

            // 4) 三星金区（±3 m）+ 精确 200 m 停车中心线 + 双侧高标杆与顶梁
            const FLinearColor GoldCol = bOvershot ? ColRed : (bInGold ? ColGreen : ColGold);
            const float GoldGain = bInGold ? 1.75f : 1.50f;
            for (double GoldOff : { -300.0, 300.0 })
            {
                AcquirePiece(false, CenterPt.PosCm + Fwd * GoldOff + FVector(0, 0, 4.0), RoadRot,
                    FVector(32.0, 1270.0, 3.0), GoldCol, GoldGain, GoldCol * 0.55f);
            }
            for (double Side : { -1.0, 1.0 })
            {
                AcquirePiece(false, CenterPt.PosCm + Right * (Side * 620.0) + FVector(0, 0, 4.0), RoadRot,
                    FVector(600.0, 32.0, 3.0), GoldCol, GoldGain, GoldCol * 0.55f);
            }
            // 正中心停止线（200 m）
            AcquirePiece(false, CenterPt.PosCm + FVector(0, 0, 4.4), RoadRot,
                FVector(58.0, 1290.0, 3.2), ColWhite, 1.55f, ColWhite * 0.7f);
            // 双侧高标柱 + 顶部跨路龙门横梁（200 m 远处一眼可见！）
            for (double Side : { -1.0, 1.0 })
            {
                const FVector Base = CenterPt.PosCm + Right * (Side * 710.0);
                AcquirePiece(true, Base + FVector(0, 0, 190.0), FRotator(0.0, CenterPt.YawDeg, 0.0),
                    FVector(28.0, 28.0, 380.0), ColDark, 0.05f, ColDark);
                AcquirePiece(true, Base + FVector(0, 0, 320.0), FRotator(0.0, CenterPt.YawDeg, 0.0),
                    FVector(36.0, 36.0, 110.0), GoldCol, GoldGain, GoldCol * 0.55f);
            }
            AcquirePiece(false, CenterPt.PosCm + FVector(0, 0, 395.0), FRotator(0.0, CenterPt.YawDeg, 0.0),
                FVector(28.0, 1440.0, 32.0), ColDark, 0.05f, ColDark);
            AcquirePiece(false, CenterPt.PosCm + FVector(0, 0, 395.0) - Fwd * 16.0, FRotator(0.0, CenterPt.YawDeg, 0.0),
                FVector(6.0, 1360.0, 18.0), GoldCol, GoldGain, GoldCol * 0.6f);

            const double AheadM = TargetRel - CurRelDist;
            if (AheadM > -18.0 && AheadM < 260.0)
            {
                FCareerWorldCallout MainCue;
                MainCue.WorldPosCm = CenterPt.PosCm + FVector(0, 0, 480.0);
                if (bInGold)
                {
                    MainCue.Title = TEXT("三星核心区 · 刹停保持");
                    MainCue.Subtitle = FString::Printf(TEXT("距中心 %.1f m"), AbsErr);
                    MainCue.AccentColor = ColGreen;
                }
                else if (bInOuter)
                {
                    MainCue.Title = bInSilver ? TEXT("二星停车区 · 刹停中") : TEXT("一星停车区 · 刹停中");
                    MainCue.Subtitle = FString::Printf(TEXT("距中心 %.1f m"), AbsErr);
                    MainCue.AccentColor = bInSilver ? ColSilver : ColCyan;
                }
                else
                {
                    MainCue.Title = TEXT("停车区中心  ·  三星 ±3 m");
                    MainCue.Subtitle = FString::Printf(TEXT("距中心 %.0f m"), FMath::Max(0.0, AheadM));
                    MainCue.AccentColor = ColGold;
                }
                MainCue.DistanceAheadM = FMath::Max(0.0, AheadM);
                MainCue.bPrimary = true;
                CareerWorldCallouts.Add(MoveTemp(MainCue));
            }
        }
    }
    else if (EventKind == TEXT("slalom") && ActiveEventGates.Num() > 0)
    {
        const double HalfW = ActiveGateHalfWidthM; // 2.6 m
        const double PostOffCm = (HalfW + 0.24) * 100.0; // 柱子位于有效门宽外侧 24 cm，视觉净空严格对齐判定宽
        int32 NextGateIdx = INDEX_NONE;
        for (int32 i = 0; i < ActiveEventGates.Num(); ++i)
        {
            if (GetCareerGateState(i) == 0)
            {
                NextGateIdx = i;
                break;
            }
        }

        for (int32 i = 0; i < ActiveEventGates.Num(); ++i)
        {
            const double GateRel = ActiveEventGates[i].X;
            const double GateLat = ActiveEventGates[i].Y;
            const int32 State = GetCareerGateState(i);
            const bool bNext = (i == NextGateIdx);

            FLinearColor GateCol = ColCyan;
            float GateGain = 1.15f;
            if (State == 1)
            {
                GateCol = ColGreen;
                GateGain = 1.35f;
            }
            else if (State == 2)
            {
                GateCol = ColRed;
                GateGain = 1.35f;
            }
            else if (bNext)
            {
                GateCol = ColAmber;
                GateGain = 1.65f;
            }

            double PitchDeg = 0.0;
            const FCoastSplinePoint GatePt = SampleRoadForMarker(StartS + GateRel, GateLat, PitchDeg);
            const FRotator RoadRot(PitchDeg, GatePt.YawDeg, 0.0);
            const FVector Fwd = FRotator(PitchDeg, GatePt.YawDeg, 0.0).Vector();
            const FVector Right = FRotator(0.0, GatePt.YawDeg + 90.0, 0.0).Vector();

            // 1) 地面门线（宽 5.2 m）+ 两侧引导边条（长 4.2 m）
            AcquirePiece(false, GatePt.PosCm + FVector(0, 0, 3.6), RoadRot,
                FVector(52.0, HalfW * 200.0, 3.0), GateCol, GateGain, GateCol * 0.55f);
            for (double Side : { -1.0, 1.0 })
            {
                AcquirePiece(false, GatePt.PosCm + Right * (Side * HalfW * 100.0) + FVector(0, 0, 3.4), RoadRot,
                    FVector(420.0, 22.0, 3.0), GateCol, GateGain * 0.88f, GateCol * 0.5f);
            }

            // 2) 左右门柱（高 3.2 m，深色柱身 + 醒目发光上半段）+ 顶部轻盈跨门横梁
            for (double Side : { -1.0, 1.0 })
            {
                const FVector Base = GatePt.PosCm + Right * (Side * PostOffCm);
                AcquirePiece(true, Base + FVector(0, 0, 160.0), FRotator(0.0, GatePt.YawDeg, 0.0),
                    FVector(24.0, 24.0, 320.0), ColDark, 0.05f, ColDark);
                AcquirePiece(true, Base + FVector(0, 0, 245.0), FRotator(0.0, GatePt.YawDeg, 0.0),
                    FVector(32.0, 32.0, 130.0), GateCol, GateGain, GateCol * 0.55f);
            }
            AcquirePiece(false, GatePt.PosCm + FVector(0, 0, 330.0), FRotator(0.0, GatePt.YawDeg, 0.0),
                FVector(22.0, PostOffCm * 2.0 + 28.0, 26.0), ColDark, 0.05f, ColDark);
            AcquirePiece(false, GatePt.PosCm + FVector(0, 0, 330.0) - Fwd * 13.0, FRotator(0.0, GatePt.YawDeg, 0.0),
                FVector(6.0, PostOffCm * 2.0, 16.0), GateCol, GateGain, GateCol * 0.6f);

            // 3) 3D 锚定浮标：突出下一道门并预告再下一道门方向
            const double AheadM = GateRel - CurRelDist;
            if (State == 0 && AheadM > 4.0 && AheadM < 240.0 && (bNext || i == NextGateIdx + 1))
            {
                const TCHAR* DirText = (i == ActiveEventGates.Num() - 1)
                    ? TEXT("↑ 终点门")
                    : (GateLat < -0.5 ? TEXT("← 靠左") : (GateLat > 0.5 ? TEXT("靠右 →") : TEXT("↑ 居中")));
                FCareerWorldCallout GateCue;
                GateCue.WorldPosCm = GatePt.PosCm + FVector(0, 0, 415.0);
                GateCue.Title = FString::Printf(TEXT("%d / %d  %s"), i + 1, ActiveEventGates.Num(), DirText);
                GateCue.Subtitle = FString::Printf(TEXT("%.0f m"), AheadM);
                GateCue.AccentColor = GateCol;
                GateCue.DistanceAheadM = AheadM;
                GateCue.bPrimary = bNext;
                CareerWorldCallouts.Add(MoveTemp(GateCue));
            }
        }
    }
    else
    {
        // sprint 赛事（覆盖三大旗舰世界全部 8 场竞速赛事，按双车道/三车道自适应门宽防穿墙）
        const double FinRel = GoalDistanceM;
        const double FinS = StartS + FinRel;
        const bool bIsNarrowTouge = (ActiveMapId == TEXT("mountain-touge"));
        const bool bNeedFullArch = (ActiveMapId != TEXT("coast-club") && ActiveMapId != TEXT("coast-final"));

        double PitchDeg = 0.0;
        const FCoastSplinePoint FinPt = SampleRoadForMarker(FinS, 0.0, PitchDeg);
        const FRotator RoadRot(PitchDeg, FinPt.YawDeg, 0.0);
        const FVector Fwd = FRotator(PitchDeg, FinPt.YawDeg, 0.0).Vector();
        const FVector Right = FRotator(0.0, FinPt.YawDeg + 90.0, 0.0).Vector();

        // 精确权威终点棋盘方格带（10 格交替黑白 + 前后琥珀发光镶边）
        constexpr int32 CheckerCols = 10;
        const double TotalW = bIsNarrowTouge ? 900.0 : 1280.0;
        const double ArchSideCm = bIsNarrowTouge ? 510.0 : 705.0;
        const double PrePostSideCm = bIsNarrowTouge ? 500.0 : 695.0;
        const double CellW = TotalW / CheckerCols;
        for (int32 c = 0; c < CheckerCols; ++c)
        {
            const double LatCm = -TotalW * 0.5 + (c + 0.5) * CellW;
            const bool bWhite = (c % 2 == 0);
            AcquirePiece(false, FinPt.PosCm + Right * LatCm + FVector(0, 0, 5.5), RoadRot,
                FVector(120.0, CellW - 2.0, 3.0), bWhite ? ColWhite : ColDark, bWhite ? 1.15f : 0.05f, bWhite ? ColWhite * 0.7f : ColDark);
        }
        AcquirePiece(false, FinPt.PosCm - Fwd * 74.0 + FVector(0, 0, 5.8), RoadRot,
            FVector(24.0, TotalW, 3.0), ColAmber, 1.45f, ColAmber * 0.6f);

        if (bNeedFullArch)
        {
            for (double Side : { -1.0, 1.0 })
            {
                const FVector Base = FinPt.PosCm + Right * (Side * ArchSideCm);
                AcquirePiece(true, Base + FVector(0, 0, 230.0), FRotator(0.0, FinPt.YawDeg, 0.0),
                    FVector(32.0, 32.0, 460.0), ColDark, 0.05f, ColDark);
                AcquirePiece(true, Base + FVector(0, 0, 375.0), FRotator(0.0, FinPt.YawDeg, 0.0),
                    FVector(40.0, 40.0, 120.0), ColAmber, 1.55f, ColAmber * 0.6f);
            }
            const double BeamSpanCm = ArchSideCm * 2.0 + 40.0;
            AcquirePiece(false, FinPt.PosCm + FVector(0, 0, 470.0), FRotator(0.0, FinPt.YawDeg, 0.0),
                FVector(34.0, BeamSpanCm, 42.0), ColDark, 0.05f, ColDark);
            AcquirePiece(false, FinPt.PosCm + FVector(0, 0, 470.0) - Fwd * 19.0, FRotator(0.0, FinPt.YawDeg, 0.0),
                FVector(6.0, BeamSpanCm - 80.0, 22.0), ColAmber, 1.60f, ColAmber * 0.6f);

            // 100 m 终点预告双侧提示柱
            if (FinRel >= 250.0)
            {
                double PrePitch = 0.0;
                const FCoastSplinePoint PrePt = SampleRoadForMarker(FinS - 100.0, 0.0, PrePitch);
                const FVector PreRight = FRotator(0.0, PrePt.YawDeg + 90.0, 0.0).Vector();
                for (double Side : { -1.0, 1.0 })
                {
                    AcquirePiece(true, PrePt.PosCm + PreRight * (Side * PrePostSideCm) + FVector(0, 0, 80.0),
                        FRotator(0.0, PrePt.YawDeg, 0.0), FVector(24.0, 24.0, 160.0), ColAmber, 1.15f, ColDark);
                }
            }
        }
        else
        {
            // 已有静态终点龙门的旧地图，在精确权威终点线两侧补低矮发光柱
            for (double Side : { -1.0, 1.0 })
            {
                const FVector Base = FinPt.PosCm + Right * (Side * ArchSideCm);
                AcquirePiece(true, Base + FVector(0, 0, 120.0), FRotator(0.0, FinPt.YawDeg, 0.0),
                    FVector(26.0, 26.0, 240.0), ColAmber, 1.40f, ColDark);
            }
        }

        const double AheadM = FinRel - CurRelDist;
        if (AheadM > 3.0 && AheadM < 340.0)
        {
            FCareerWorldCallout FinCue;
            FinCue.WorldPosCm = FinPt.PosCm + FVector(0, 0, bNeedFullArch ? 560.0 : 410.0);
            FinCue.Title = TEXT("终点线");
            FinCue.Subtitle = FString::Printf(TEXT("%.0f m"), AheadM);
            FinCue.AccentColor = ColAmber;
            FinCue.DistanceAheadM = AheadM;
            FinCue.bPrimary = true;
            CareerWorldCallouts.Add(MoveTemp(FinCue));
        }
    }

    for (int32 i = UsedCount; i < CareerMarkerComps.Num(); ++i)
    {
        if (CareerMarkerComps[i] && CareerMarkerComps[i]->IsVisible())
        {
            CareerMarkerComps[i]->SetVisibility(false, false);
        }
    }
}

void ACareerBridgeGameMode::InitUdpBridge()
{
    ISocketSubsystem* Sub = ISocketSubsystem::Get(PLATFORM_SOCKETSUBSYSTEM);
    if (!Sub)
    {
        return;
    }
    UdpSocket = Sub->CreateSocket(NAME_DGram, TEXT("CareerPhysicsBridgeUDP"), false);
    if (!UdpSocket)
    {
        return;
    }
    UdpRecvBuf.SetNumUninitialized(65536);
    UdpNumericText.SetNumUninitialized(UdpRecvBuf.Num());
    UdpSenderAddr = Sub->CreateInternetAddr();
    PoseRing.Reserve(25);
    LatestTrafficStates.Reserve(MAX_TRAFFIC_CARS);

    UdpSocket->SetNonBlocking(true);
    UdpSocket->SetReuseAddr(true);
    int32 RecvSize = 131072;
    UdpSocket->SetReceiveBufferSize(RecvSize, RecvSize);

    TSharedRef<FInternetAddr> LocalAddr = Sub->CreateInternetAddr();
    bool bValid = false;
    LocalAddr->SetIp(TEXT("127.0.0.1"), bValid);
    LocalAddr->SetPort(bLiveGameHost ? LEGACY_UE_PORT : 0);
    if (UdpSocket->Bind(*LocalAddr))
    {
        TSharedRef<FInternetAddr> BoundAddr = Sub->CreateInternetAddr();
        UdpSocket->GetAddress(*BoundAddr);
        LocalUdpPort = BoundAddr->GetPort();
    }

    PythonAddr = Sub->CreateInternetAddr();
    PythonAddr->SetIp(TEXT("127.0.0.1"), bValid);
    PythonAddr->SetPort(LEGACY_PY_PORT);
}

void ACareerBridgeGameMode::ShutdownUdpBridge()
{
    if (UdpSocket)
    {
        UdpSocket->Close();
        ISocketSubsystem::Get(PLATFORM_SOCKETSUBSYSTEM)->DestroySocket(UdpSocket);
        UdpSocket = nullptr;
    }
}

void ACareerBridgeGameMode::LaunchEmbeddedSimBackend()
{
#if PLATFORM_WINDOWS
    if (bLiveGameHost || ShotStation >= 0.0 || LocalUdpPort <= 0)
    {
        return;
    }

    struct FSimCandidate
    {
        FString PythonExe;
        FString HostScript;
        FString WorkDir;
    };
    const FString BaseDir = FPaths::ConvertRelativePathToFull(FPlatformProcess::BaseDir());
    const FString ProjDir = FPaths::ConvertRelativePathToFull(FPaths::ProjectDir());
    TArray<FSimCandidate> Candidates;
    Candidates.Add({
        FPaths::Combine(BaseDir, TEXT("../Sim/python/pythonw.exe")),
        FPaths::Combine(BaseDir, TEXT("../Sim/ue5_game_host.py")),
        FPaths::Combine(BaseDir, TEXT("../Sim")),
    });
    Candidates.Add({
        FPaths::Combine(BaseDir, TEXT("../Sim/python/python.exe")),
        FPaths::Combine(BaseDir, TEXT("../Sim/ue5_game_host.py")),
        FPaths::Combine(BaseDir, TEXT("../Sim")),
    });
    Candidates.Add({
        FPaths::Combine(ProjDir, TEXT("Binaries/Sim/python/pythonw.exe")),
        FPaths::Combine(ProjDir, TEXT("Binaries/Sim/ue5_game_host.py")),
        FPaths::Combine(ProjDir, TEXT("Binaries/Sim")),
    });
    Candidates.Add({
        FPaths::Combine(ProjDir, TEXT("Binaries/Sim/python/python.exe")),
        FPaths::Combine(ProjDir, TEXT("Binaries/Sim/ue5_game_host.py")),
        FPaths::Combine(ProjDir, TEXT("Binaries/Sim")),
    });
    Candidates.Add({
        FPaths::Combine(ProjDir, TEXT("../.venv/Scripts/python.exe")),
        FPaths::Combine(ProjDir, TEXT("../tools/ue5/ue5_game_host.py")),
        FPaths::Combine(ProjDir, TEXT("..")),
    });

    FSimCandidate Chosen;
    bool bFound = false;
    for (const FSimCandidate& C : Candidates)
    {
        FString Py = C.PythonExe;
        FString Sc = C.HostScript;
        FPaths::CollapseRelativeDirectories(Py);
        FPaths::CollapseRelativeDirectories(Sc);
        if (FPaths::FileExists(Py) && FPaths::FileExists(Sc))
        {
            Chosen.PythonExe = Py;
            Chosen.HostScript = Sc;
            Chosen.WorkDir = C.WorkDir;
            FPaths::CollapseRelativeDirectories(Chosen.WorkDir);
            bFound = true;
            break;
        }
    }

    if (!bFound)
    {
        UE_LOG(LogTemp, Error, TEXT("Embedded simulation runtime not found."));
        return;
    }

    const uint32 MyPid = FPlatformProcess::GetCurrentProcessId();
    const FString TargetMapId = !LaunchMapId.IsEmpty() ? LaunchMapId : ActiveMapId;
    const FString TargetMode = !LaunchRunMode.IsEmpty() ? LaunchRunMode : RunMode;
    FString TargetEventId = LaunchEventId;
    if (TargetEventId.IsEmpty())
    {
        if (const FSimMapItem* CurMap = FindMapById(TargetMapId); CurMap && !CurMap->DefaultEventId.IsEmpty())
        {
            TargetEventId = CurMap->DefaultEventId;
        }
    }
    FString CmdLine = FString::Printf(
        TEXT("\"%s\" -s \"%s\" --ue-port %d --parent-pid %u --map %s --run-mode %s --traffic-density %s"),
        *Chosen.PythonExe,
        *Chosen.HostScript,
        LocalUdpPort,
        MyPid,
        *TargetMapId,
        TargetMode.IsEmpty() ? TEXT("career") : *TargetMode,
        TrafficDensity.IsEmpty() ? TEXT("normal") : *TrafficDensity);
    if (!TargetEventId.IsEmpty())
    {
        CmdLine += FString::Printf(TEXT(" --event %s"), *TargetEventId);
    }

    HANDLE Job = ::CreateJobObjectW(nullptr, nullptr);
    if (Job)
    {
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION Info = {};
        Info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        ::SetInformationJobObject(Job, JobObjectExtendedLimitInformation, &Info, sizeof(Info));
    }

    STARTUPINFOW StartupInfo = {};
    StartupInfo.cb = sizeof(StartupInfo);
    StartupInfo.dwFlags = STARTF_USESHOWWINDOW;
    StartupInfo.wShowWindow = SW_HIDE;
    PROCESS_INFORMATION ProcInfo = {};
    TArray<WIDECHAR> MutableCmd;
    MutableCmd.Append(*CmdLine, CmdLine.Len());
    MutableCmd.Add(0);

    const BOOL bOk = ::CreateProcessW(
        nullptr,
        MutableCmd.GetData(),
        nullptr,
        nullptr,
        0,
        CREATE_NO_WINDOW | CREATE_SUSPENDED,
        nullptr,
        *Chosen.WorkDir,
        &StartupInfo,
        &ProcInfo);

    if (bOk)
    {
        if (Job)
        {
            ::AssignProcessToJobObject(Job, ProcInfo.hProcess);
        }
        ::ResumeThread(ProcInfo.hThread);
        ::CloseHandle(ProcInfo.hThread);
        SimProcessHandle = ProcInfo.hProcess;
        SimJobHandle = Job;
    }
    else
    {
        if (Job)
        {
            ::CloseHandle(Job);
        }
        UE_LOG(LogTemp, Error, TEXT("Failed to spawn embedded simulation process."));
    }
#endif
}

void ACareerBridgeGameMode::ShutdownEmbeddedSimBackend()
{
    SendSimpleCommand(TEXT("quit"));
#if PLATFORM_WINDOWS
    if (SimProcessHandle)
    {
        ::WaitForSingleObject(static_cast<HANDLE>(SimProcessHandle), 2500);
        ::CloseHandle(static_cast<HANDLE>(SimProcessHandle));
        SimProcessHandle = nullptr;
    }
    if (SimJobHandle)
    {
        ::CloseHandle(static_cast<HANDLE>(SimJobHandle));
        SimJobHandle = nullptr;
    }
#endif
}

void ACareerBridgeGameMode::SendSimpleCommand(const FString& Op)
{
    SendJsonCommand(FString::Printf(TEXT("{\"op\":\"%s\"}"), *Op));
}

void ACareerBridgeGameMode::SendJsonCommand(const FString& JsonBody)
{
    if (!UdpSocket || !PythonAddr.IsValid())
    {
        return;
    }
    ++CmdSeq;
    const FString Msg = FString::Printf(TEXT("CMD %d %s\n"), CmdSeq, *JsonBody);
    FTCHARToUTF8 Utf8(*Msg);
    int32 Sent = 0;
    UdpSocket->SendTo(reinterpret_cast<const uint8*>(Utf8.Get()), Utf8.Length(), Sent, *PythonAddr);
}

void ACareerBridgeGameMode::RequestQuitGame()
{
    SendSimpleCommand(TEXT("quit"));
    FPlatformMisc::RequestExit(false);
}

void ACareerBridgeGameMode::SendControlPacket(int32 KeysMask, int32 ActionFlag)
{
    if (!UdpSocket || !PythonAddr.IsValid())
    {
        return;
    }
    const double NowSec = FPlatformTime::Seconds();
    const double HeartbeatInterval = (RacePhaseCode == 1 || RacePhaseCode == 2) ? (1.0 / 60.0) : (1.0 / 15.0);
    const bool bChanged = (KeysMask != LastSentKeysMask) || (ActionFlag != 0) || bLastSentAnalog;
    if (!bChanged && (NowSec - LastSentCtrlTimeSec) < HeartbeatInterval)
    {
        return;
    }
    LastSentKeysMask = KeysMask;
    bLastSentAnalog = false;
    LastSentCtrlTimeSec = NowSec;
    if (ActionFlag != 0)
    {
        ++ActionSeq;
    }
    ANSICHAR Msg[64];
    const int32 Length = FCStringAnsi::Snprintf(Msg, UE_ARRAY_COUNT(Msg), "CTRL %d %d %d\n", KeysMask, ActionFlag, ActionSeq);
    int32 Sent = 0;
    UdpSocket->SendTo(reinterpret_cast<const uint8*>(Msg), Length, Sent, *PythonAddr);
}

void ACareerBridgeGameMode::SendAnalogControlPacket(double Throttle, double Brake, double Steer, int32 ActionFlag, int32 KeysMask)
{
    if (!UdpSocket || !PythonAddr.IsValid())
    {
        return;
    }
    const double ClampedThrottle = FMath::Clamp(Throttle, 0.0, 1.0);
    const double ClampedBrake = FMath::Clamp(Brake, 0.0, 1.0);
    const double ClampedSteer = FMath::Clamp(Steer, -1.0, 1.0);
    const double NowSec = FPlatformTime::Seconds();
    const double HeartbeatInterval = (RacePhaseCode == 1 || RacePhaseCode == 2) ? (1.0 / 60.0) : (1.0 / 15.0);
    const bool bChanged = !bLastSentAnalog
        || (KeysMask != LastSentKeysMask)
        || (ActionFlag != 0)
        || (FMath::Abs(ClampedThrottle - LastSentAnalogThrottle) > 0.002)
        || (FMath::Abs(ClampedBrake - LastSentAnalogBrake) > 0.002)
        || (FMath::Abs(ClampedSteer - LastSentAnalogSteer) > 0.002);
    if (!bChanged && (NowSec - LastSentCtrlTimeSec) < HeartbeatInterval)
    {
        return;
    }
    LastSentKeysMask = KeysMask;
    bLastSentAnalog = true;
    LastSentAnalogThrottle = ClampedThrottle;
    LastSentAnalogBrake = ClampedBrake;
    LastSentAnalogSteer = ClampedSteer;
    LastSentCtrlTimeSec = NowSec;
    if (ActionFlag != 0)
    {
        ++ActionSeq;
    }
    ANSICHAR Msg[96];
    const int32 Length = FCStringAnsi::Snprintf(
        Msg, UE_ARRAY_COUNT(Msg),
        "CTRLA %.4f %.4f %.4f %d %d %d\n",
        ClampedThrottle, ClampedBrake, ClampedSteer, ActionFlag, ActionSeq, KeysMask);
    int32 Sent = 0;
    UdpSocket->SendTo(reinterpret_cast<const uint8*>(Msg), Length, Sent, *PythonAddr);
}

void ACareerBridgeGameMode::HandleWindowCommand(const FString& Cmd)
{
    if (Cmd == TEXT("QUIT"))
    {
        FPlatformMisc::RequestExit(false);
        return;
    }
    if (!GEngine || !GEngine->GameViewport)
    {
        return;
    }
    TSharedPtr<SWindow> Win = GEngine->GameViewport->GetWindow();
    if (!Win.IsValid())
    {
        return;
    }
    if (Cmd == TEXT("HIDE"))
    {
        Win->Minimize();
    }
    else if (Cmd == TEXT("SHOW"))
    {
        if (Win->IsWindowMinimized())
        {
            Win->Restore();
        }
        Win->BringToFront(true);
    }
}

void ACareerBridgeGameMode::ParseStateJson(const FString& JsonText)
{
    if (JsonText == LastStateJson)
    {
        return;
    }
    LastStateJson = JsonText;

    TSharedPtr<FJsonObject> Root;
    const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(JsonText);
    if (!FJsonSerializer::Deserialize(Reader, Root) || !Root.IsValid())
    {
        return;
    }

    Root->TryGetStringField(TEXT("run_mode"), RunMode);
    Root->TryGetStringField(TEXT("notice"), StatusNotice);
    int32 IncomingToastSeq = 0;
    FString IncomingToastText;
    if (Root->TryGetNumberField(TEXT("toast_seq"), IncomingToastSeq) && IncomingToastSeq > LastToastSeq)
    {
        Root->TryGetStringField(TEXT("toast_text"), IncomingToastText);
        if (bInitialStateReceived && !IncomingToastText.IsEmpty())
        {
            HudToastText = IncomingToastText;
            HudToastExpireTime = Elapsed + 2.4;
        }
        LastToastSeq = IncomingToastSeq;
    }
    Root->TryGetBoolField(TEXT("telemetry_recording"), bTelemetryRecording);
    Root->TryGetNumberField(TEXT("telemetry_frames"), TelemetryFrames);
    Root->TryGetBoolField(TEXT("ai_enabled"), bAiDrivingEnabled);
    Root->TryGetBoolField(TEXT("ai_xray_enabled"), bAiXrayEnabled);
    Root->TryGetBoolField(TEXT("ai_demo_recording"), bAiDemoRecording);
    Root->TryGetBoolField(TEXT("ai_dagger_capturing"), bAiDaggerCapturing);
    Root->TryGetNumberField(TEXT("ai_demo_frames"), AiDemoBufferedFrames);
    Root->TryGetStringField(TEXT("ai_ghost_label"), AiGhostLabel);
    Root->TryGetBoolField(TEXT("ai_training_trial"), bAiTrainingTrial);
    Root->TryGetStringField(TEXT("ai_label"), AiStatusLabel);
    if (const TSharedPtr<FJsonObject>* Training = nullptr;
        Root->TryGetObjectField(TEXT("ai_training"), Training) && Training && Training->IsValid())
    {
        const FJsonObject& Data = **Training;
        Data.TryGetStringField(TEXT("status"), AiTrainingStatus);
        AiTrainingPhaseLabel.Reset();
        Data.TryGetStringField(TEXT("phase_label"), AiTrainingPhaseLabel);
        AiLastFailureSpot.Reset();
        Data.TryGetStringField(TEXT("last_failure_spot"), AiLastFailureSpot);
        Data.TryGetStringField(TEXT("ghost_opponent"), AiGhostOpponent);
        Data.TryGetStringField(TEXT("scenario_id"), AiTrainingScenarioId);
        Data.TryGetStringField(TEXT("scenario_name"), AiTrainingScenarioName);
        Data.TryGetStringField(TEXT("surface_id"), AiTrainingSurfaceId);
        Data.TryGetStringField(TEXT("surface_name"), AiTrainingSurfaceName);
        AiHistoryScenarioId = AiTrainingScenarioId;
        AiHistorySurfaceId = AiTrainingSurfaceId;
        Data.TryGetStringField(TEXT("history_scenario_id"), AiHistoryScenarioId);
        Data.TryGetStringField(TEXT("history_surface_id"), AiHistorySurfaceId);
        Data.TryGetStringField(TEXT("algo"), AiTrainingAlgo);
        Data.TryGetNumberField(TEXT("hidden_dim"), AiTrainingHiddenDim);
        Data.TryGetStringField(TEXT("init_mode"), AiTrainingInitMode);
        Data.TryGetBoolField(TEXT("curriculum"), bAiTrainingCurriculum);
        Data.TryGetNumberField(TEXT("curriculum_stage"), AiTrainingCurriculumStage);
        Data.TryGetStringField(TEXT("curriculum_label"), AiTrainingCurriculumLabel);
        Data.TryGetStringField(TEXT("advice"), AiTrainingAdvice);
        Data.TryGetStringField(TEXT("driver_id"), AiTrainingDriverId);
        Data.TryGetStringField(TEXT("driver_name"), AiTrainingDriverName);
        Data.TryGetNumberField(TEXT("generation"), AiTrainingGeneration);
        Data.TryGetStringField(TEXT("license_tier"), AiTrainingLicenseTier);
        Data.TryGetNumberField(TEXT("license_score"), AiTrainingLicenseScore);
        Data.TryGetNumberField(TEXT("elapsed"), AiTrainingElapsed);
        Data.TryGetNumberField(TEXT("duration"), AiTrainingDuration);
        Data.TryGetNumberField(TEXT("train_duration"), AiTrainingPreferredDuration);
        Data.TryGetNumberField(TEXT("updates"), AiTrainingUpdates);
        Data.TryGetNumberField(TEXT("total_env_steps"), AiTrainingTotalSteps);
        Data.TryGetNumberField(TEXT("steps_per_sec"), AiTrainingStepsPerSec);
        Data.TryGetNumberField(TEXT("best_collisions"), AiTrainingCollisions);
        Data.TryGetNumberField(TEXT("best_overtakes"), AiTrainingOvertakes);
        Data.TryGetNumberField(TEXT("traffic"), AiTrainingTrafficCount);
        Data.TryGetNumberField(TEXT("rate_index"), AiTrainingRate);
        Data.TryGetNumberField(TEXT("explore_index"), AiTrainingExplore);
        Data.TryGetBoolField(TEXT("use_demos"), bAiTrainingUseDemos);
        Data.TryGetStringField(TEXT("reward_preset"), AiTrainingRewardPreset);
        if (const TSharedPtr<FJsonObject>* Rw = nullptr;
            Data.TryGetObjectField(TEXT("reward_weights"), Rw) && Rw && Rw->IsValid())
        {
            double Wv = 1.0;
            if ((*Rw)->TryGetNumberField(TEXT("speed_weight"), Wv)) AiTrainingRewardWeights[0] = static_cast<float>(Wv);
            if ((*Rw)->TryGetNumberField(TEXT("safety_weight"), Wv)) AiTrainingRewardWeights[1] = static_cast<float>(Wv);
            if ((*Rw)->TryGetNumberField(TEXT("lane_weight"), Wv)) AiTrainingRewardWeights[2] = static_cast<float>(Wv);
            if ((*Rw)->TryGetNumberField(TEXT("smooth_weight"), Wv)) AiTrainingRewardWeights[3] = static_cast<float>(Wv);
            if ((*Rw)->TryGetNumberField(TEXT("overtake_weight"), Wv)) AiTrainingRewardWeights[4] = static_cast<float>(Wv);
        }
        bAiTrainingStateSynced = true;
        Data.TryGetNumberField(TEXT("demo_count"), AiTrainingDemoCount);
        Data.TryGetNumberField(TEXT("dagger_count"), AiTrainingDaggerCount);
        AiScenarioDemoCounts.Reset();
        if (const TSharedPtr<FJsonObject>* ScDemos = nullptr;
            Data.TryGetObjectField(TEXT("scenario_demo_counts"), ScDemos) && ScDemos && ScDemos->IsValid())
        {
            for (const TPair<FString, TSharedPtr<FJsonValue>>& Pair : (*ScDemos)->Values)
            {
                if (Pair.Value.IsValid())
                {
                    AiScenarioDemoCounts.Add(Pair.Key, FMath::Max(0, static_cast<int32>(Pair.Value->AsNumber())));
                }
            }
        }
        AiTrainingBaselineM = -1.0;
        AiTrainingBestM = -1.0;
        AiTrainingBaselineSpeedKmh = -1.0;
        AiTrainingBestSpeedKmh = -1.0;
        AiTrainingBestSafetyPct = -1.0;
        Data.TryGetNumberField(TEXT("baseline_m"), AiTrainingBaselineM);
        Data.TryGetNumberField(TEXT("best_m"), AiTrainingBestM);
        Data.TryGetNumberField(TEXT("baseline_speed_kmh"), AiTrainingBaselineSpeedKmh);
        Data.TryGetNumberField(TEXT("best_speed_kmh"), AiTrainingBestSpeedKmh);
        Data.TryGetNumberField(TEXT("best_safety_pct"), AiTrainingBestSafetyPct);

        const auto ReadFloatArr = [&Data](const TCHAR* Key, TArray<float>& Dest)
        {
            Dest.Reset();
            if (const TArray<TSharedPtr<FJsonValue>>* Arr = nullptr; Data.TryGetArrayField(Key, Arr) && Arr)
            {
                for (const TSharedPtr<FJsonValue>& Item : *Arr)
                {
                    Dest.Add(static_cast<float>(Item->AsNumber()));
                }
            }
        };
        ReadFloatArr(TEXT("points"), AiTrainingPoints);
        ReadFloatArr(TEXT("speed_points"), AiTrainingSpeedPoints);
        ReadFloatArr(TEXT("safety_points"), AiTrainingSafetyPoints);
        ReadFloatArr(TEXT("reward_points"), AiTrainingRewardPoints);
        AiTrainingPointAccepted.Reset();
        if (const TArray<TSharedPtr<FJsonValue>>* AccArr = nullptr;
            Data.TryGetArrayField(TEXT("point_accepted"), AccArr) && AccArr)
        {
            for (const TSharedPtr<FJsonValue>& Item : *AccArr)
            {
                AiTrainingPointAccepted.Add(Item.IsValid() && Item->AsBool());
            }
        }

        AiFailCollision = AiFailOffroad = AiFailStalled = AiFailFinished = AiFailTimeLimit = 0;
        if (const TSharedPtr<FJsonObject>* Fails = nullptr;
            Data.TryGetObjectField(TEXT("failure_counts"), Fails) && Fails && Fails->IsValid())
        {
            (*Fails)->TryGetNumberField(TEXT("collision"), AiFailCollision);
            (*Fails)->TryGetNumberField(TEXT("offroad"), AiFailOffroad);
            (*Fails)->TryGetNumberField(TEXT("stalled"), AiFailStalled);
            (*Fails)->TryGetNumberField(TEXT("finished"), AiFailFinished);
            (*Fails)->TryGetNumberField(TEXT("time_limit"), AiFailTimeLimit);
        }

        if (const TSharedPtr<FJsonObject>* Radar = nullptr;
            Data.TryGetObjectField(TEXT("radar"), Radar) && Radar && Radar->IsValid())
        {
            (*Radar)->TryGetNumberField(TEXT("speed"), AiRadar[0]);
            (*Radar)->TryGetNumberField(TEXT("safety"), AiRadar[1]);
            (*Radar)->TryGetNumberField(TEXT("smooth"), AiRadar[2]);
            (*Radar)->TryGetNumberField(TEXT("overtake"), AiRadar[3]);
            (*Radar)->TryGetNumberField(TEXT("wet_adapt"), AiRadar[4]);
        }

        AiRoster.Reset();
        if (const TArray<TSharedPtr<FJsonValue>>* RosterArr = nullptr;
            Data.TryGetArrayField(TEXT("roster"), RosterArr) && RosterArr)
        {
            for (const TSharedPtr<FJsonValue>& Val : *RosterArr)
            {
                const TSharedPtr<FJsonObject>* Obj = nullptr;
                if (!Val->TryGetObject(Obj) || !Obj || !Obj->IsValid()) continue;
                FAiDriverItem Item;
                (*Obj)->TryGetStringField(TEXT("driver_id"), Item.DriverId);
                (*Obj)->TryGetStringField(TEXT("name"), Item.Name);
                (*Obj)->TryGetStringField(TEXT("parent_id"), Item.ParentId);
                (*Obj)->TryGetNumberField(TEXT("generation"), Item.Generation);
                (*Obj)->TryGetStringField(TEXT("algo"), Item.Algo);
                (*Obj)->TryGetNumberField(TEXT("hidden_dim"), Item.HiddenDim);
                (*Obj)->TryGetStringField(TEXT("scenario_id"), Item.ScenarioId);
                (*Obj)->TryGetStringField(TEXT("surface_id"), Item.SurfaceId);
                (*Obj)->TryGetNumberField(TEXT("total_steps"), Item.TotalSteps);
                (*Obj)->TryGetNumberField(TEXT("best_distance_m"), Item.BestDistanceM);
                (*Obj)->TryGetNumberField(TEXT("best_speed_kmh"), Item.BestSpeedKmh);
                (*Obj)->TryGetNumberField(TEXT("best_collisions"), Item.BestCollisions);
                (*Obj)->TryGetStringField(TEXT("license_tier"), Item.LicenseTier);
                (*Obj)->TryGetNumberField(TEXT("license_score"), Item.LicenseScore);
                (*Obj)->TryGetNumberField(TEXT("gp_races"), Item.GpRaces);
                (*Obj)->TryGetNumberField(TEXT("gp_wins"), Item.GpWins);
                if (const TArray<TSharedPtr<FJsonValue>>* TagArr = nullptr;
                    (*Obj)->TryGetArrayField(TEXT("style_tags"), TagArr) && TagArr)
                {
                    for (const TSharedPtr<FJsonValue>& TV : *TagArr)
                    {
                        if (TV.IsValid()) Item.StyleTags.Add(TV->AsString());
                    }
                }
                if (const TArray<TSharedPtr<FJsonValue>>* ClArr = nullptr;
                    (*Obj)->TryGetArrayField(TEXT("challenge_cleared"), ClArr) && ClArr)
                {
                    Item.ChallengeClearedCount = ClArr->Num();
                }
                AiRoster.Add(MoveTemp(Item));
            }
        }

        AiDriverStyleTags.Reset();
        if (const TArray<TSharedPtr<FJsonValue>>* ActiveTags = nullptr;
            Data.TryGetArrayField(TEXT("style_tags"), ActiveTags) && ActiveTags)
        {
            for (const TSharedPtr<FJsonValue>& TV : *ActiveTags)
            {
                if (TV.IsValid()) AiDriverStyleTags.Add(TV->AsString());
            }
        }
        Data.TryGetNumberField(TEXT("challenge_cleared_count"), AiChallengeClearedCount);
        Data.TryGetNumberField(TEXT("challenge_total_count"), AiChallengeTotalCount);
        Data.TryGetNumberField(TEXT("gp_races"), AiDriverGpRaces);
        Data.TryGetNumberField(TEXT("gp_wins"), AiDriverGpWins);
        Data.TryGetNumberField(TEXT("gp_podiums"), AiDriverGpPodiums);

        AiChallenges.Reset();
        if (const TArray<TSharedPtr<FJsonValue>>* ChArr = nullptr;
            Data.TryGetArrayField(TEXT("challenges"), ChArr) && ChArr)
        {
            for (const TSharedPtr<FJsonValue>& Val : *ChArr)
            {
                const TSharedPtr<FJsonObject>* Obj = nullptr;
                if (!Val.IsValid() || !Val->TryGetObject(Obj) || !Obj || !Obj->IsValid()) continue;
                FAiChallengeItem Ch;
                (*Obj)->TryGetStringField(TEXT("id"), Ch.Id);
                (*Obj)->TryGetNumberField(TEXT("order"), Ch.Order);
                (*Obj)->TryGetStringField(TEXT("title"), Ch.Title);
                (*Obj)->TryGetStringField(TEXT("short_title"), Ch.ShortTitle);
                (*Obj)->TryGetStringField(TEXT("subtitle"), Ch.Subtitle);
                (*Obj)->TryGetStringField(TEXT("scenario_id"), Ch.ScenarioId);
                (*Obj)->TryGetStringField(TEXT("surface_id"), Ch.SurfaceId);
                (*Obj)->TryGetNumberField(TEXT("traffic"), Ch.Traffic);
                (*Obj)->TryGetNumberField(TEXT("target_distance_m"), Ch.TargetDistanceM);
                (*Obj)->TryGetNumberField(TEXT("max_seconds"), Ch.MaxSeconds);
                (*Obj)->TryGetNumberField(TEXT("min_speed_kmh"), Ch.MinSpeedKmh);
                (*Obj)->TryGetNumberField(TEXT("min_overtakes"), Ch.MinOvertakes);
                (*Obj)->TryGetStringField(TEXT("default_init_mode"), Ch.DefaultInitMode);
                (*Obj)->TryGetStringField(TEXT("recommended_style"), Ch.RecommendedStyle);
                (*Obj)->TryGetBoolField(TEXT("beat_rule"), Ch.bBeatRule);
                (*Obj)->TryGetBoolField(TEXT("cleared"), Ch.bCleared);
                AiChallenges.Add(MoveTemp(Ch));
            }
        }

        AiScenarioRecords.Reset();
        if (const TSharedPtr<FJsonObject>* ScRecs = nullptr;
            Data.TryGetObjectField(TEXT("scenario_records"), ScRecs) && ScRecs && ScRecs->IsValid())
        {
            for (const TPair<FString, TSharedPtr<FJsonValue>>& Pair : (*ScRecs)->Values)
            {
                const TSharedPtr<FJsonObject>* RecObj = nullptr;
                if (!Pair.Value.IsValid() || !Pair.Value->TryGetObject(RecObj) || !RecObj || !RecObj->IsValid())
                {
                    continue;
                }
                FAiScenarioRecord Rec;
                (*RecObj)->TryGetNumberField(TEXT("best_m"), Rec.BestDistanceM);
                (*RecObj)->TryGetNumberField(TEXT("best_speed_kmh"), Rec.BestSpeedKmh);
                (*RecObj)->TryGetNumberField(TEXT("best_collisions"), Rec.BestCollisions);
                (*RecObj)->TryGetNumberField(TEXT("best_safety_pct"), Rec.BestSafetyPct);
                (*RecObj)->TryGetNumberField(TEXT("best_overtakes"), Rec.BestOvertakes);
                if (Rec.BestDistanceM >= 0.0)
                {
                    AiScenarioRecords.Add(Pair.Key, Rec);
                }
            }
        }

        AiLicenseItems.Reset();
        AiLicenseTierNote.Reset();
        bHasAiWeakestExam = false;
        if (const TSharedPtr<FJsonObject>* Lic = nullptr;
            Data.TryGetObjectField(TEXT("license_report"), Lic) && Lic && Lic->IsValid())
        {
            (*Lic)->TryGetStringField(TEXT("tier_note"), AiLicenseTierNote);
            if (const TSharedPtr<FJsonObject>* WeakObj = nullptr;
                (*Lic)->TryGetObjectField(TEXT("weakest_item"), WeakObj) && WeakObj && WeakObj->IsValid())
            {
                FAiLicenseItem Weak;
                (*WeakObj)->TryGetStringField(TEXT("label"), Weak.Label);
                (*WeakObj)->TryGetStringField(TEXT("scenario_id"), Weak.ScenarioId);
                (*WeakObj)->TryGetStringField(TEXT("surface_id"), Weak.SurfaceId);
                (*WeakObj)->TryGetNumberField(TEXT("traffic"), Weak.Traffic);
                (*WeakObj)->TryGetNumberField(TEXT("score"), Weak.Score);
                if (!Weak.ScenarioId.IsEmpty())
                {
                    AiWeakestExamItem = MoveTemp(Weak);
                    bHasAiWeakestExam = true;
                }
            }
            if (const TArray<TSharedPtr<FJsonValue>>* Items = nullptr;
                (*Lic)->TryGetArrayField(TEXT("items"), Items) && Items)
            {
                for (const TSharedPtr<FJsonValue>& Val : *Items)
                {
                    const TSharedPtr<FJsonObject>* Obj = nullptr;
                    if (!Val->TryGetObject(Obj) || !Obj || !Obj->IsValid()) continue;
                    FAiLicenseItem Row;
                    (*Obj)->TryGetStringField(TEXT("label"), Row.Label);
                    (*Obj)->TryGetStringField(TEXT("scenario_id"), Row.ScenarioId);
                    (*Obj)->TryGetStringField(TEXT("surface_id"), Row.SurfaceId);
                    (*Obj)->TryGetNumberField(TEXT("traffic"), Row.Traffic);
                    (*Obj)->TryGetNumberField(TEXT("score"), Row.Score);
                    (*Obj)->TryGetNumberField(TEXT("distance_m"), Row.DistanceM);
                    (*Obj)->TryGetNumberField(TEXT("speed_kmh"), Row.SpeedKmh);
                    (*Obj)->TryGetNumberField(TEXT("collisions"), Row.Collisions);
                    (*Obj)->TryGetBoolField(TEXT("passed"), Row.bPassed);
                    AiLicenseItems.Add(MoveTemp(Row));
                }
            }
        }
    }
    AiTrainingResult.Reset();
    if (const TSharedPtr<FJsonObject>* Trial = nullptr;
        Root->TryGetObjectField(TEXT("ai_training_result"), Trial) && Trial && Trial->IsValid())
    {
        (*Trial)->TryGetStringField(TEXT("notice"), AiTrainingResult);
    }
    Root->TryGetStringField(TEXT("ai_arena_mode"), AiArenaMode);
    Root->TryGetNumberField(TEXT("ai_coach_cmd"), AiCoachCmd);
    Root->TryGetBoolField(TEXT("ai_inplace_teaching"), bAiInplaceTeaching);
    Root->TryGetStringField(TEXT("active_map_id"), ActiveMapId);
    Root->TryGetStringField(TEXT("active_ue_level"), ActiveUeLevel);
    Root->TryGetStringField(TEXT("active_spline_name"), ActiveSplineName);
    Root->TryGetStringField(TEXT("traffic_density"), TrafficDensity);
    Root->TryGetStringField(TEXT("weather_mode"), WeatherMode);
    Root->TryGetNumberField(TEXT("weather_chapter"), WeatherChapterPref);
    if (!bInitialStateReceived || RacePhaseCode != 0)
    {
        Root->TryGetBoolField(TEXT("endless_challenge"), bEndlessChallenge);
    }
    Root->TryGetNumberField(TEXT("endless_distance"), EndlessDistanceM);
    Root->TryGetNumberField(TEXT("endless_collisions"), EndlessCollisions);
    double StateTileAdv = 0.0;
    if (Root->TryGetNumberField(TEXT("tile_advance_m"), StateTileAdv) && StateTileAdv > 10.0 && bEndlessTilesActive)
    {
        TileAdvanceM = StateTileAdv;
    }
    int32 StateTileSeed = 0;
    if (Root->TryGetNumberField(TEXT("tile_seed"), StateTileSeed) && bEndlessTilesActive)
    {
        const int64 NewSeed = int64(StateTileSeed);
        if (NewSeed != TileSeed)
        {
            TileSeed = NewSeed;
            UpdateEndlessTileWindow(CurrentBaseCell, true);
        }
    }

    if (const TArray<TSharedPtr<FJsonValue>>* MapsArr = nullptr; Root->TryGetArrayField(TEXT("maps"), MapsArr) && MapsArr && MapsArr->Num() > 0)
    {
        MapCatalog.Reset();
        for (const TSharedPtr<FJsonValue>& Val : *MapsArr)
        {
            const TSharedPtr<FJsonObject> Obj = Val.IsValid() ? Val->AsObject() : nullptr;
            if (!Obj.IsValid()) continue;
            FSimMapItem Item;
            Obj->TryGetStringField(TEXT("id"), Item.Id);
            Obj->TryGetStringField(TEXT("name"), Item.Name);
            Obj->TryGetStringField(TEXT("theme"), Item.Theme);
            Obj->TryGetStringField(TEXT("subtitle"), Item.Subtitle);
            Obj->TryGetStringField(TEXT("ue_level"), Item.UeLevel);
            Obj->TryGetStringField(TEXT("spline_name"), Item.SplineName);
            Obj->TryGetStringField(TEXT("track"), Item.Track);
            Obj->TryGetStringField(TEXT("road_shape"), Item.RoadShape);
            Obj->TryGetNumberField(TEXT("seed"), Item.Seed);
            Obj->TryGetNumberField(TEXT("distance"), Item.Distance);
            Obj->TryGetNumberField(TEXT("tile_advance_m"), Item.TileAdvanceM);
            Obj->TryGetBoolField(TEXT("is_endless"), Item.bIsEndless);
            Obj->TryGetStringField(TEXT("category"), Item.Category);
            Obj->TryGetStringField(TEXT("thumb"), Item.Thumb);
            Obj->TryGetStringField(TEXT("default_event_id"), Item.DefaultEventId);
            Obj->TryGetBoolField(TEXT("active"), Item.bActive);
            MapCatalog.Add(MoveTemp(Item));
        }
    }
    ApplyActiveMapMetaFromCatalog();

    if (const TSharedPtr<FJsonObject>* Ev = nullptr; Root->TryGetObjectField(TEXT("event"), Ev) && Ev && (*Ev).IsValid())
    {
        FString ActiveEvId;
        if ((*Ev)->TryGetStringField(TEXT("id"), ActiveEvId) && !ActiveEvId.IsEmpty())
        {
            ActiveEventId = ActiveEvId;
            if (!bInitialStateReceived)
            {
                SelectedEventId = ActiveEvId;
            }
        }
        (*Ev)->TryGetStringField(TEXT("name"), EventName);
        (*Ev)->TryGetStringField(TEXT("kind"), EventKind);
        (*Ev)->TryGetNumberField(TEXT("distance"), GoalDistanceM);
        (*Ev)->TryGetNumberField(TEXT("gold"), GoldTargetS);
        (*Ev)->TryGetNumberField(TEXT("silver"), SilverTargetS);
        (*Ev)->TryGetStringField(TEXT("goal"), EventGoal);
        (*Ev)->TryGetStringField(TEXT("tip"), EventTip);
        (*Ev)->TryGetNumberField(TEXT("best_stars"), EventBestStars);
        bHasEventBest = (*Ev)->TryGetNumberField(TEXT("best_seconds"), EventBestSeconds);
        double GateHw = 2.6;
        if ((*Ev)->TryGetNumberField(TEXT("gate_half_width"), GateHw) && GateHw > 0.5)
        {
            ActiveGateHalfWidthM = GateHw;
        }
        double StartProg = 0.0;
        if ((*Ev)->TryGetNumberField(TEXT("start_progress"), StartProg))
        {
            CareerStartProgressM = StartProg;
        }
        if (const TArray<TSharedPtr<FJsonValue>>* GatesArr = nullptr; (*Ev)->TryGetArrayField(TEXT("gates"), GatesArr) && GatesArr)
        {
            ActiveEventGates.Reset();
            for (const TSharedPtr<FJsonValue>& GVal : *GatesArr)
            {
                const TArray<TSharedPtr<FJsonValue>>* Pair = nullptr;
                if (GVal.IsValid() && GVal->TryGetArray(Pair) && Pair && Pair->Num() >= 2)
                {
                    ActiveEventGates.Add(FVector2D((*Pair)[0]->AsNumber(), (*Pair)[1]->AsNumber()));
                }
            }
        }
    }

    if (const TArray<TSharedPtr<FJsonValue>>* EvArr = nullptr; Root->TryGetArrayField(TEXT("events"), EvArr) && EvArr)
    {
        CareerEvents.Reset();
        for (const TSharedPtr<FJsonValue>& Val : *EvArr)
        {
            const TSharedPtr<FJsonObject> Obj = Val.IsValid() ? Val->AsObject() : nullptr;
            if (!Obj.IsValid()) continue;
            FSimEventItem Item;
            Obj->TryGetStringField(TEXT("id"), Item.Id);
            Obj->TryGetStringField(TEXT("name"), Item.Name);
            Obj->TryGetNumberField(TEXT("chapter"), Item.Chapter);
            Obj->TryGetStringField(TEXT("chapter_name"), Item.ChapterName);
            Obj->TryGetStringField(TEXT("kind"), Item.Kind);
            Obj->TryGetNumberField(TEXT("distance"), Item.Distance);
            Obj->TryGetNumberField(TEXT("limit"), Item.Limit);
            Obj->TryGetNumberField(TEXT("unlock"), Item.Unlock);
            Obj->TryGetBoolField(TEXT("unlocked"), Item.bUnlocked);
            Obj->TryGetBoolField(TEXT("playable"), Item.bPlayable);
            Obj->TryGetNumberField(TEXT("gold"), Item.Gold);
            Obj->TryGetNumberField(TEXT("silver"), Item.Silver);
            Obj->TryGetStringField(TEXT("goal"), Item.Goal);
            Obj->TryGetStringField(TEXT("tip"), Item.Tip);
            Obj->TryGetNumberField(TEXT("best_stars"), Item.BestStars);
            Item.bHasBest = Obj->TryGetNumberField(TEXT("best_seconds"), Item.BestSeconds);
            Obj->TryGetStringField(TEXT("map_id"), Item.MapId);
            Obj->TryGetStringField(TEXT("ue_level"), Item.UeLevel);
            Obj->TryGetStringField(TEXT("map_name"), Item.MapName);
            Obj->TryGetStringField(TEXT("map_theme"), Item.MapTheme);
            Obj->TryGetStringField(TEXT("thumb"), Item.Thumb);
            if (const TArray<TSharedPtr<FJsonValue>>* TArr = nullptr; Obj->TryGetArrayField(TEXT("targets"), TArr) && TArr)
            {
                for (const TSharedPtr<FJsonValue>& TVal : *TArr)
                {
                    if (TVal.IsValid()) Item.Targets.Add(TVal->AsString());
                }
            }
            CareerEvents.Add(MoveTemp(Item));
        }
        if (!bInitialStateReceived)
        {
            if (const FSimEventItem* SelEv = FindEventById(SelectedEventId))
            {
                BoardChapter = FMath::Clamp(SelEv->Chapter, 0, 2);
            }
        }
    }

    if (const TSharedPtr<FJsonObject>* Cr = nullptr; Root->TryGetObjectField(TEXT("career"), Cr) && Cr && (*Cr).IsValid())
    {
        (*Cr)->TryGetNumberField(TEXT("stars"), TotalCareerStars);
        (*Cr)->TryGetNumberField(TEXT("credits"), TotalCareerCredits);
        (*Cr)->TryGetStringField(TEXT("recommended_id"), RecommendedEventId);
        (*Cr)->TryGetStringField(TEXT("recommended_name"), RecommendedEventName);
    }

    if (const TSharedPtr<FJsonObject>* Vh = nullptr; Root->TryGetObjectField(TEXT("vehicle"), Vh) && Vh && (*Vh).IsValid())
    {
        FString NextCarId = ActiveCarId;
        (*Vh)->TryGetStringField(TEXT("id"), NextCarId);
        ActiveCarId = NextCarId;
        (*Vh)->TryGetStringField(TEXT("name"), ActiveCarName);
        (*Vh)->TryGetStringField(TEXT("category"), ActiveCarCategory);
        (*Vh)->TryGetStringField(TEXT("drive"), ActiveCarDrive);
        (*Vh)->TryGetStringField(TEXT("controller_mode"), VehicleControllerMode);
        (*Vh)->TryGetStringField(TEXT("pi_letter"), ActiveCarPiLetter);
        (*Vh)->TryGetNumberField(TEXT("pi_score"), ActiveCarPiScore);
        (*Vh)->TryGetNumberField(TEXT("mass_kg"), ActiveCarMassKg);
        (*Vh)->TryGetNumberField(TEXT("power_kw"), ActiveCarPowerKw);
        (*Vh)->TryGetNumberField(TEXT("peak_torque_nm"), ActiveCarTorqueNm);
        double Sp = 0.6, Spw = 0.6, Sl = 0.55, Sb = 0.65;
        if ((*Vh)->TryGetNumberField(TEXT("stat_power"), Sp)) StatPower = float(Sp);
        if ((*Vh)->TryGetNumberField(TEXT("stat_pw"), Spw)) StatPw = float(Spw);
        if ((*Vh)->TryGetNumberField(TEXT("stat_light"), Sl)) StatLight = float(Sl);
        if ((*Vh)->TryGetNumberField(TEXT("stat_brake"), Sb)) StatBrake = float(Sb);
        (*Vh)->TryGetNumberField(TEXT("front_stiffness_kn"), FrontStiffnessKn);
        (*Vh)->TryGetNumberField(TEXT("rear_stiffness_kn"), RearStiffnessKn);
        (*Vh)->TryGetNumberField(TEXT("front_brake_pct"), FrontBrakePct);
        (*Vh)->TryGetNumberField(TEXT("brake_torque_nm"), BrakeTorqueNm);
        (*Vh)->TryGetNumberField(TEXT("spring_kn"), SpringKn);
        (*Vh)->TryGetNumberField(TEXT("wheel_radius_mm"), WheelRadiusMm);
        (*Vh)->TryGetNumberField(TEXT("paint_index"), ActivePaintIndex);
        (*Vh)->TryGetStringField(TEXT("paint_name"), ActivePaintName);
        (*Vh)->TryGetBoolField(TEXT("can_restore"), bCanRestoreStock);
        (*Vh)->TryGetBoolField(TEXT("is_modified"), bVehicleModified);
        if (ForcedShotCarId.IsEmpty() && !ActiveCarId.IsEmpty() && ActiveCarId != LoadedCarId)
        {
            ApplyActiveVehicleMesh(ActiveCarId);
        }
    }

    if (const TSharedPtr<FJsonObject>* St = nullptr; Root->TryGetObjectField(TEXT("settings"), St) && St && (*St).IsValid())
    {
        (*St)->TryGetStringField(TEXT("driving_mode"), DrivingModeStr);
        (*St)->TryGetBoolField(TEXT("abs"), bAbsEnabled);
        (*St)->TryGetBoolField(TEXT("tcs"), bTcsEnabled);
        (*St)->TryGetBoolField(TEXT("esc"), bEscEnabled);
        (*St)->TryGetBoolField(TEXT("use_mph"), bUseMph);
        (*St)->TryGetNumberField(TEXT("fov"), BaseFovDeg);
        (*St)->TryGetBoolField(TEXT("dynamic_fov"), bDynamicFov);
        (*St)->TryGetNumberField(TEXT("master_volume"), MasterVolume);
        (*St)->TryGetNumberField(TEXT("effects_volume"), EffectsVolume);
        (*St)->TryGetNumberField(TEXT("engine_volume"), EngineVolume);
        (*St)->TryGetNumberField(TEXT("music_volume"), MusicVolume);
        (*St)->TryGetNumberField(TEXT("ui_volume"), UiVolume);
        (*St)->TryGetNumberField(TEXT("radio_station"), RadioStation);
        (*St)->TryGetStringField(TEXT("radio_name"), RadioName);
        (*St)->TryGetStringField(TEXT("radio_station_name"), RadioStationName);
        (*St)->TryGetStringField(TEXT("radio_track_title"), RadioTrackTitle);
        (*St)->TryGetStringField(TEXT("radio_track_author"), RadioTrackAuthor);
        (*St)->TryGetStringField(TEXT("radio_track_pos"), RadioTrackPos);
        (*St)->TryGetStringField(TEXT("radio_tagline"), RadioTagline);
        (*St)->TryGetStringField(TEXT("scene_music_label"), SceneMusicLabel);
        (*St)->TryGetBoolField(TEXT("muted"), bAudioMuted);
    }

    if (const TArray<TSharedPtr<FJsonValue>>* CarsArr = nullptr; Root->TryGetArrayField(TEXT("cars"), CarsArr) && CarsArr)
    {
        GarageCars.Reset();
        for (const TSharedPtr<FJsonValue>& Val : *CarsArr)
        {
            const TSharedPtr<FJsonObject> Obj = Val.IsValid() ? Val->AsObject() : nullptr;
            if (!Obj.IsValid()) continue;
            FSimCarItem Item;
            Obj->TryGetStringField(TEXT("id"), Item.Id);
            Obj->TryGetStringField(TEXT("name"), Item.Name);
            Obj->TryGetStringField(TEXT("category"), Item.Category);
            Obj->TryGetStringField(TEXT("desc"), Item.Desc);
            Obj->TryGetNumberField(TEXT("mass_kg"), Item.MassKg);
            Obj->TryGetNumberField(TEXT("power_kw"), Item.PowerKw);
            Obj->TryGetStringField(TEXT("pi_letter"), Item.PiLetter);
            Obj->TryGetNumberField(TEXT("pi_score"), Item.PiScore);
            Obj->TryGetStringField(TEXT("drive"), Item.Drive);
            Obj->TryGetNumberField(TEXT("unlock"), Item.Unlock);
            Obj->TryGetBoolField(TEXT("unlocked"), Item.bUnlocked);
            Obj->TryGetBoolField(TEXT("selected"), Item.bSelected);
            GarageCars.Add(MoveTemp(Item));
        }
    }

    if (const TArray<TSharedPtr<FJsonValue>>* PaintsArr = nullptr; Root->TryGetArrayField(TEXT("paints"), PaintsArr) && PaintsArr)
    {
        PaintList.Reset();
        for (const TSharedPtr<FJsonValue>& Val : *PaintsArr)
        {
            const TSharedPtr<FJsonObject> Obj = Val.IsValid() ? Val->AsObject() : nullptr;
            if (!Obj.IsValid()) continue;
            FSimPaintItem Item;
            double R = 0.8, G = 0.12, B = 0.025;
            Obj->TryGetNumberField(TEXT("index"), Item.Index);
            Obj->TryGetStringField(TEXT("name"), Item.Name);
            Obj->TryGetStringField(TEXT("note"), Item.Note);
            Obj->TryGetNumberField(TEXT("r"), R);
            Obj->TryGetNumberField(TEXT("g"), G);
            Obj->TryGetNumberField(TEXT("b"), B);
            Obj->TryGetBoolField(TEXT("selected"), Item.bSelected);
            Item.Color = FLinearColor(float(R), float(G), float(B), 1.0f);
            if (Item.bSelected && !Item.Color.Equals(CurrentPaintColor, 0.002f))
            {
                CurrentPaintColor = Item.Color;
                bPaintDirty = true;
            }
            PaintList.Add(MoveTemp(Item));
        }
    }

    if (const TArray<TSharedPtr<FJsonValue>>* PartsArr = nullptr; Root->TryGetArrayField(TEXT("parts"), PartsArr) && PartsArr)
    {
        TuningParts.Reset();
        for (const TSharedPtr<FJsonValue>& Val : *PartsArr)
        {
            const TSharedPtr<FJsonObject> Obj = Val.IsValid() ? Val->AsObject() : nullptr;
            if (!Obj.IsValid()) continue;
            FSimPartItem Item;
            Obj->TryGetStringField(TEXT("id"), Item.Id);
            Obj->TryGetStringField(TEXT("topic"), Item.Topic);
            Obj->TryGetStringField(TEXT("name"), Item.Name);
            Obj->TryGetStringField(TEXT("hardware"), Item.Hardware);
            Obj->TryGetStringField(TEXT("desc"), Item.Desc);
            Obj->TryGetBoolField(TEXT("installed"), Item.bInstalled);
            TuningParts.Add(MoveTemp(Item));
        }
    }

    if (const TArray<TSharedPtr<FJsonValue>>* GrpArr = nullptr; Root->TryGetArrayField(TEXT("setup_groups"), GrpArr) && GrpArr)
    {
        SetupGroups.Reset();
        for (const TSharedPtr<FJsonValue>& Val : *GrpArr)
        {
            const TSharedPtr<FJsonObject> Obj = Val.IsValid() ? Val->AsObject() : nullptr;
            if (!Obj.IsValid()) continue;
            FSimSetupGroup Item;
            Obj->TryGetStringField(TEXT("id"), Item.Id);
            Obj->TryGetStringField(TEXT("title"), Item.Title);
            Obj->TryGetStringField(TEXT("help"), Item.Help);
            SetupGroups.Add(MoveTemp(Item));
        }
    }

    if (const TArray<TSharedPtr<FJsonValue>>* FldArr = nullptr; Root->TryGetArrayField(TEXT("setup_fields"), FldArr) && FldArr)
    {
        SetupFields.Reset();
        for (const TSharedPtr<FJsonValue>& Val : *FldArr)
        {
            const TSharedPtr<FJsonObject> Obj = Val.IsValid() ? Val->AsObject() : nullptr;
            if (!Obj.IsValid()) continue;
            FSimSetupField Item;
            Obj->TryGetStringField(TEXT("key"), Item.Key);
            Obj->TryGetStringField(TEXT("group"), Item.Group);
            Obj->TryGetStringField(TEXT("title"), Item.Title);
            Obj->TryGetStringField(TEXT("unit"), Item.Unit);
            Obj->TryGetNumberField(TEXT("value"), Item.Value);
            Obj->TryGetNumberField(TEXT("stock"), Item.Stock);
            Obj->TryGetNumberField(TEXT("low"), Item.Low);
            Obj->TryGetNumberField(TEXT("high"), Item.High);
            Obj->TryGetNumberField(TEXT("step"), Item.Step);
            Obj->TryGetNumberField(TEXT("decimals"), Item.Decimals);
            Obj->TryGetBoolField(TEXT("locked"), Item.bLocked);
            SetupFields.Add(MoveTemp(Item));
        }
    }

    const TSharedPtr<FJsonObject>* ResObj = nullptr;
    if (Root->TryGetObjectField(TEXT("result"), ResObj) && ResObj && (*ResObj).IsValid())
    {
        LastResult.bValid = true;
        (*ResObj)->TryGetBoolField(TEXT("succeeded"), LastResult.bSucceeded);
        (*ResObj)->TryGetNumberField(TEXT("stars"), LastResult.Stars);
        (*ResObj)->TryGetNumberField(TEXT("elapsed"), LastResult.Elapsed);
        (*ResObj)->TryGetNumberField(TEXT("distance"), LastResult.Distance);
        (*ResObj)->TryGetStringField(TEXT("reason"), LastResult.Reason);
        (*ResObj)->TryGetNumberField(TEXT("credits_earned"), LastResult.CreditsEarned);
        LastResult.bHasBest = (*ResObj)->TryGetNumberField(TEXT("best_seconds"), LastResult.BestSeconds);
        (*ResObj)->TryGetNumberField(TEXT("best_stars"), LastResult.BestStars);
    }
    else
    {
        LastResult.bValid = false;
    }

    bInitialStateReceived = true;
    ++StateRevision;

    if (bPendingAutoStart && bBridgeConnected)
    {
        bPendingAutoStart = false;
        if (RacePhaseCode == 0)
        {
            bLaunchingRun = false;
            if (PendingAiAutoAction == 2)
            {
                PendingAiAutoAction = 0;
                const FString Sc = PendingAiScenarioId.IsEmpty() ? TEXT("coastal-corridor") : PendingAiScenarioId;
                const FString Sf = PendingAiSurfaceId.IsEmpty() ? TEXT("dry") : PendingAiSurfaceId;
                StartRunJsonSafe(FString::Printf(
                    TEXT("{\"op\":\"trial_ai_training\",\"challenge_id\":\"%s\",\"scenario_id\":\"%s\",\"surface_id\":\"%s\",\"traffic\":%d}"),
                    *PendingAiChallengeId, *Sc, *Sf, PendingAiTraffic));
            }
            else if (PendingAiAutoAction == 4)
            {
                PendingAiAutoAction = 0;
                const FString Sc = PendingAiScenarioId.IsEmpty() ? TEXT("coastal-corridor") : PendingAiScenarioId;
                const FString Sf = PendingAiSurfaceId.IsEmpty() ? TEXT("dry") : PendingAiSurfaceId;
                const FString St = PendingAiStylePreset.IsEmpty() ? TEXT("balanced") : PendingAiStylePreset;
                const FString In = PendingAiInitMode.IsEmpty() ? TEXT("continue") : PendingAiInitMode;
                StartRunJsonSafe(FString::Printf(
                    TEXT("{\"op\":\"start_live_evolution\",\"challenge_id\":\"%s\",\"scenario_id\":\"%s\",\"surface_id\":\"%s\",\"style_preset\":\"%s\",\"init_mode\":\"%s\",\"traffic\":%d}"),
                    *PendingAiChallengeId, *Sc, *Sf, *St, *In, PendingAiTraffic));
            }
            else if (PendingAiAutoAction == 5)
            {
                PendingAiAutoAction = 0;
                const FString Sc = PendingAiScenarioId.IsEmpty() ? TEXT("metro-interchange") : PendingAiScenarioId;
                const FString Sf = PendingAiSurfaceId.IsEmpty() ? TEXT("dry") : PendingAiSurfaceId;
                StartRunJsonSafe(FString::Printf(
                    TEXT("{\"op\":\"start_ai_grand_prix\",\"scenario_id\":\"%s\",\"surface_id\":\"%s\"}"),
                    *Sc, *Sf));
            }
            else if (PendingAiAutoAction == 6)
            {
                PendingAiAutoAction = 0;
                const FString Sc = PendingAiScenarioId.IsEmpty() ? TEXT("metro-interchange") : PendingAiScenarioId;
                const FString Sf = PendingAiSurfaceId.IsEmpty() ? TEXT("dry") : PendingAiSurfaceId;
                StartRunJsonSafe(FString::Printf(
                    TEXT("{\"op\":\"start_ai_rival_1v1\",\"scenario_id\":\"%s\",\"surface_id\":\"%s\"}"),
                    *Sc, *Sf));
            }
            else if (LaunchRunMode == TEXT("endless") || LaunchRunMode == TEXT("distance_challenge"))
            {
                const bool bChallenge = (LaunchRunMode == TEXT("distance_challenge"));
                const FString UseDensity = !LaunchTrafficDensity.IsEmpty() ? LaunchTrafficDensity : TrafficDensity;
                StartRunJsonSafe(FString::Printf(
                    TEXT("{\"op\":\"start_endless\",\"map_id\":\"%s\",\"traffic_density\":\"%s\",\"challenge\":%s}"),
                    *ActiveMapId,
                    UseDensity.IsEmpty() ? TEXT("normal") : *UseDensity,
                    bChallenge ? TEXT("true") : TEXT("false")));
            }
            else if (LaunchRunMode == TEXT("free_drive"))
            {
                StartRunJsonSafe(FString::Printf(TEXT("{\"op\":\"start_free_drive\",\"map_id\":\"%s\"}"), *ActiveMapId));
            }
            else
            {
                const FString TargetEv = !LaunchEventId.IsEmpty() ? LaunchEventId : SelectedEventId;
                if (!TargetEv.IsEmpty())
                {
                    StartRunJsonSafe(FString::Printf(TEXT("{\"op\":\"start_career\",\"event_id\":\"%s\"}"), *TargetEv));
                }
                else
                {
                    StartRunSafe(TEXT("start_career"));
                }
            }
        }
        else
        {
            bLaunchingRun = false;
        }
    }
}

bool ACareerBridgeGameMode::PollHostPackets()
{
    if (!UdpSocket)
    {
        return false;
    }
    bool bGotAny = false;
    int32 BytesRead = 0;
    while (UdpSocket->RecvFrom(UdpRecvBuf.GetData(), UdpRecvBuf.Num() - 1, BytesRead, *UdpSenderAddr) && BytesRead > 0)
    {
        UdpRecvBuf[BytesRead] = 0;
        const ANSICHAR* Packet = reinterpret_cast<const ANSICHAR*>(UdpRecvBuf.GetData());
        while (FCharAnsi::IsWhitespace(*Packet))
        {
            ++Packet;
        }
        const int32 SenderPort = UdpSenderAddr->GetPort();
        if (SenderPort > 0 && PythonAddr.IsValid())
        {
            PythonAddr->SetPort(SenderPort);
        }

        const bool bSnapshot = FCStringAnsi::Strnicmp(Packet, "SNAP ", 5) == 0;
        const bool bTraffic = FCStringAnsi::Strnicmp(Packet, "TRAF ", 5) == 0;
        const bool bGhost = FCStringAnsi::Strnicmp(Packet, "GHOST ", 6) == 0;
        if (!bSnapshot && !bTraffic && !bGhost)
        {
            const FString Line = FString(UTF8_TO_TCHAR(Packet)).TrimStartAndEnd();
            if (Line.StartsWith(TEXT("HELLO ")))
            {
                const int32 Port = FCString::Atoi(*Line + 6);
                if (Port > 0 && PythonAddr.IsValid())
                {
                    PythonAddr->SetPort(Port);
                    bBridgeConnected = true;
                    LastSnapshotTime = FPlatformTime::Seconds();
                    SendSimpleCommand(TEXT("sync_state"));
                }
            }
            else if (Line.StartsWith(TEXT("STATE ")))
            {
                bBridgeConnected = true;
                LastSnapshotTime = FPlatformTime::Seconds();
                ParseStateJson(Line.Mid(6));
            }
            else if (Line.StartsWith(TEXT("AIXRAY ")))
            {
                ParseAiXrayPacket(Line.Mid(7));
            }
            else if (Line.StartsWith(TEXT("AIGHOST ")))
            {
                ParseAiGhostPacket(Line.Mid(8));
            }
            else if (Line.StartsWith(TEXT("AIFLEET ")))
            {
                ParseAiFleetPacket(Line.Mid(8));
            }
            else if (Line.StartsWith(TEXT("AIMARK ")))
            {
                ParseAiMarkPacket(Line.Mid(7));
            }
            else if (Line.StartsWith(TEXT("AIEVO ")))
            {
                ParseAiEvoPacket(Line.Mid(6));
            }
            else if (Line.StartsWith(TEXT("AIRACE ")))
            {
                ParseAiRacePacket(Line.Mid(7));
            }
            else if (Line.StartsWith(TEXT("AICOACH ")))
            {
                ParseAiCoachPacket(Line.Mid(8));
            }
            else if (Line.StartsWith(TEXT("ADREF ")))
            {
                ParseAdRefPacket(Line.Mid(6));
            }
            else if (Line.StartsWith(TEXT("ADTRAJ ")))
            {
                ParseAdTrajPacket(Line.Mid(7));
            }
            else if (Line.StartsWith(TEXT("ADOBS ")))
            {
                ParseAdObsPacket(Line.Mid(6), false);
            }
            else if (Line.StartsWith(TEXT("ADPERC ")))
            {
                ParseAdObsPacket(Line.Mid(7), true);
            }
            else if (Line.StartsWith(TEXT("ADPRED ")))
            {
                ParseAdPredPacket(Line.Mid(7));
            }
            else if (Line.StartsWith(TEXT("WEATHER ")))
            {
                ParseWeatherPacket(Line.Mid(8));
            }
            else if (Line == TEXT("HIDE") || Line == TEXT("SHOW") || Line == TEXT("QUIT"))
            {
                HandleWindowCommand(Line);
            }
            continue;
        }

        // The wire format uses ASCII for the numeric packets. Widen into reusable storage.
        TCHAR* Text = UdpNumericText.GetData();
        for (const ANSICHAR* Byte = Packet; *Byte; ++Byte)
        {
            *Text++ = static_cast<TCHAR>(*Byte);
        }
        *Text = 0;
        if (bGhost)
        {
            ParseGhostPacket(UdpNumericText.GetData() + 6);
            continue;
        }
        const TCHAR* Cursor = UdpNumericText.GetData() + 5;
        if (bTraffic)
        {
            ParseTrafficPacket(Cursor);
            continue;
        }

        const TCHAR* Parts[42];
        int32 NumParts = 1; // Index 0 is the SNAP header.
        while (*Cursor && NumParts < UE_ARRAY_COUNT(Parts))
        {
            if (FChar::IsWhitespace(*Cursor))
            {
                ++Cursor;
                continue;
            }
            Parts[NumParts++] = Cursor;
            do
            {
                ++Cursor;
            }
            while (*Cursor && !FChar::IsWhitespace(*Cursor));
        }
        if (NumParts >= 12)
        {
            const double Xm = FCString::Atod(Parts[1]);
            const double Ym = FCString::Atod(Parts[2]);
            const double Zm = FCString::Atod(Parts[3]);
            const double Heading = FCString::Atod(Parts[4]);
            const double Pitch = FCString::Atod(Parts[5]);
            const double Roll = FCString::Atod(Parts[6]);
            CarSpeedKph = FCString::Atod(Parts[7]);
            CarGear = FCString::Strtoi(Parts[8], nullptr, 10);
            CarRpm = FCString::Atod(Parts[9]);
            CarProgressM = FCString::Atod(Parts[10]);
            if (NumParts >= 17)
            {
                GoalDistanceM = FCString::Atod(Parts[11]);
                RaceElapsedS = FCString::Atod(Parts[12]);
                const int32 NewPhase = FCString::Strtoi(Parts[13], nullptr, 10);
                if (NewPhase != RacePhaseCode)
                {
                    if (NewPhase == 1 || NewPhase == 2)
                    {
                        bSettingsFromPause = false;
                        bLaunchingRun = false;
                    }
                    else if (NewPhase == 0)
                    {
                        bLaunchingRun = false;
                    }
                    RacePhaseCode = NewPhase;
                    ++StateRevision;
                }
                CountdownNumber = FCString::Strtoi(Parts[14], nullptr, 10);
                GoldTargetS = FCString::Atod(Parts[15]);
                SilverTargetS = FCString::Atod(Parts[16]);
            }
            if (NumParts >= 22)
            {
                bUseMph = FCString::Strtoi(Parts[17], nullptr, 10) != 0;
                AssistsMask = FCString::Strtoi(Parts[18], nullptr, 10);
                const FLinearColor NextPaint(
                    float(FCString::Atod(Parts[19])),
                    float(FCString::Atod(Parts[20])),
                    float(FCString::Atod(Parts[21])),
                    1.0f);
                if (!NextPaint.Equals(CurrentPaintColor, 0.002f))
                {
                    CurrentPaintColor = NextPaint;
                    bPaintDirty = true;
                }
            }

            FVector NewPosCm = CdToUeLocation(Xm, Ym, Zm);
            if (bEndlessTilesActive && TileAdvanceM > 1.0)
            {
                const int64 NewCell = FMath::FloorToInt64(Ym / TileAdvanceM);
                if (NewCell != CurrentBaseCell)
                {
                    UpdateEndlessTileWindow(NewCell, false);
                }
                NewPosCm.X -= CellShiftCm;
            }
            const FRotator NewRot(Pitch, CdHeadingToUeYaw(Heading), Roll);
            const FQuat NewQuat = NewRot.Quaternion();
            FVector NewVelCm = FVector::ZeroVector;
            double NewSimTime = (LatestSimTime >= 0.0) ? (LatestSimTime + 1.0 / 120.0) : 0.0;
            // SNAP 协议字段索引：22=steer, 23=collisions, 24=vx, 25=vy, 26=vz, 27=sim_t, 28=signed_speed_mps, 29=front_steer_deg
            if (NumParts >= 24)
            {
                EndlessCollisions = FCString::Strtoi(Parts[23], nullptr, 10);
            }
            if (NumParts >= 27)
            {
                NewVelCm = CdToUeLocation(
                    FCString::Atod(Parts[24]),
                    FCString::Atod(Parts[25]),
                    FCString::Atod(Parts[26]));
            }
            if (NumParts >= 28)
            {
                NewSimTime = FCString::Atod(Parts[27]);
            }
            if (NumParts >= 30)
            {
                SignedSpeedMps = FCString::Atod(Parts[28]);
                FrontSteerDegTarget = FMath::Clamp(FCString::Atod(Parts[29]), -35.0, 35.0);
            }
            else
            {
                SignedSpeedMps = CarSpeedKph / 3.6;
                if (NumParts >= 23)
                {
                    FrontSteerDegTarget = FMath::Clamp(FCString::Atod(Parts[22]) * 26.0, -30.0, 30.0);
                }
            }
            const bool bLargeJump = bCarPoseInitialized && (FVector::DistSquared(NewPosCm, SimTargetPosCm) > 250000.0);
            const bool bSimReset = (LatestSimTime >= 0.0 && NewSimTime < LatestSimTime - 0.05);
            const auto ReadScalar = [&Parts, NumParts](int32 Index, float Min, float Max)
            {
                const double Value = Index < NumParts ? FCString::Atod(Parts[Index]) : 0.0;
                return FMath::IsFinite(Value) ? float(FMath::Clamp(Value, double(Min), double(Max))) : 0.0f;
            };
            SimImpactIntensity = ReadScalar(30, 0.0f, 1.0f);
            SimTireSlip = ReadScalar(31, 0.0f, 1.0f);
            SimLatG = ReadScalar(32, -TNumericLimits<float>::Max(), TNumericLimits<float>::Max());
            SimLongG = ReadScalar(33, -TNumericLimits<float>::Max(), TNumericLimits<float>::Max());
            SimThrottle = ReadScalar(34, 0.0f, 1.0f);
            SimBrake = ReadScalar(35, 0.0f, 1.0f);
            if (NumParts >= 40)
            {
                const double StartProg = FCString::Atod(Parts[36]);
                if (FMath::IsFinite(StartProg))
                {
                    CareerStartProgressM = StartProg;
                }
                CareerGateMask = FCString::Strtoi(Parts[37], nullptr, 10);
                const double ParkErr = FCString::Atod(Parts[38]);
                CareerParkingSignedErrM = FMath::IsFinite(ParkErr) ? ParkErr : -9999.0;
                CareerStoppingPct = ReadScalar(39, 0.0f, 1.0f);
            }

            if (bSimReset)
            {
            }

            if (!bCarPoseInitialized || bLargeJump || bSimReset || RacePhaseCode == 0 || RacePhaseCode == 1)
            {
                RearViewBlend = 0.0;
                PoseRing.Reset();
                RenderSimTime = -1.0;
                bForceSnapPose = true;
            }
            if (PoseRing.Num() == 0 || NewSimTime > PoseRing.Last().SimTime + 1e-5)
            {
                FSimPoseSample Sample;
                Sample.SimTime = NewSimTime;
                Sample.PosCm = NewPosCm;
                Sample.VelCm = NewVelCm;
                Sample.Quat = NewQuat;
                PoseRing.Add(Sample);
                if (PoseRing.Num() > 24)
                {
                    PoseRing.RemoveAt(0, PoseRing.Num() - 24, EAllowShrinking::No);
                }
            }
            SimTargetPosCm = NewPosCm;
            SimTargetVelCm = NewVelCm;
            SimTargetQuat = NewQuat;
            LatestSimTime = NewSimTime;
            SimSnapRecvTime = FPlatformTime::Seconds();
            bCarPoseInitialized = true;
            bBridgeConnected = true;
            LastSnapshotTime = SimSnapRecvTime;
            bGotAny = true;
        }
    }
    return bGotAny;
}

void ACareerBridgeGameMode::SetTileInstanceHidden(FEndlessTileInstance& Tile, bool bHide, bool bForce)
{
    if (!bForce && Tile.bHidden == bHide)
    {
        return;
    }
    if (Tile.RootActor)
    {
        Tile.RootActor->SetActorHiddenInGame(bHide);
    }
    for (TObjectPtr<AActor>& Child : Tile.AttachedActors)
    {
        if (Child)
        {
            Child->SetActorHiddenInGame(bHide);
        }
    }
    Tile.bHidden = bHide;
}

void ACareerBridgeGameMode::InitEndlessTilePools()
{
    bEndlessTilesActive = false;
    bEndlessAmberMode = false;
    TileAdvanceM = 0.0;
    TileSeed = 0;
    CurrentBaseCell = 0;
    CellShiftCm = 0.0;
    if (bShaderPrewarmActive)
    {
        PauseShaderFileCache();
        RemoveShaderPrewarm();
    }
    MorningTilePool.Reset();
    for (int32 i = 0; i < 4; ++i)
    {
        AmberTilePools[i].Reset();
    }

    // 预计算与 Python HighwayCurve(23, hills=True) 逐位一致的 y_table
    if (AmberYTable.Num() != 1001)
    {
        AmberYTable.SetNumUninitialized(1001);
        AmberYTable[0] = 0.0;
        auto ForwardSlope = [](double T) -> double
        {
            const double D = HighwaySlope(T);
            return FMath::Sqrt(FMath::Max(1e-8, 1.0 - (60.0 * D) * (60.0 * D) - (12.0 * D) * (12.0 * D)));
        };
        double Prev = ForwardSlope(0.0);
        for (int32 s = 1; s <= 1000; ++s)
        {
            const double Cur = ForwardSlope(double(s) / CELL_LENGTH_M);
            AmberYTable[s] = AmberYTable[s - 1] + 0.5 * (Prev + Cur);
            Prev = Cur;
        }
    }

    auto ConfigureTileActor = [](AActor* Actor)
    {
        FString Key = Actor->GetName();
        TInlineComponentArray<UPrimitiveComponent*> Components(Actor);
        for (UPrimitiveComponent* Comp : Components)
        {
            if (const UStaticMeshComponent* StaticComp = Cast<UStaticMeshComponent>(Comp))
            {
                if (const UStaticMesh* Mesh = StaticComp->GetStaticMesh())
                {
                    Key += TEXT(" ");
                    Key += Mesh->GetName();
                }
            }
        }
        const bool bSmallProp = Key.Contains(TEXT("Grass"), ESearchCase::IgnoreCase)
            || Key.Contains(TEXT("Flower"), ESearchCase::IgnoreCase)
            || Key.Contains(TEXT("Lavender"), ESearchCase::IgnoreCase)
            || Key.Contains(TEXT("Shrub"), ESearchCase::IgnoreCase)
            || Key.Contains(TEXT("Bush"), ESearchCase::IgnoreCase)
            || Key.Contains(TEXT("Rail"), ESearchCase::IgnoreCase);
        for (UPrimitiveComponent* Comp : Components)
        {
            Comp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
            Comp->SetGenerateOverlapEvents(false);
            Comp->bAffectDistanceFieldLighting = false;
            if (bSmallProp)
            {
                Comp->bAffectDynamicIndirectLighting = false;
            }
            Comp->MarkRenderStateDirty();
        }
    };

    auto CollectPool = [this, &ConfigureTileActor](const FName& TagName, TArray<FEndlessTileInstance>& OutPool)
    {
        TArray<AActor*> Found;
        UGameplayStatics::GetAllActorsWithTag(this, TagName, Found);
        Found.Sort([](const AActor& A, const AActor& B) { return A.GetName() < B.GetName(); });
        for (AActor* Root : Found)
        {
            if (!Root) continue;
            FEndlessTileInstance Inst;
            Inst.RootActor = Root;
            ConfigureTileActor(Root);
            TArray<AActor*> RawChildren;
            Root->GetAttachedActors(RawChildren, true, true);
            for (AActor* Child : RawChildren)
            {
                if (Child)
                {
                    ConfigureTileActor(Child);
                    Inst.AttachedActors.Add(Child);
                }
            }
            OutPool.Add(MoveTemp(Inst));
        }
    };

    CollectPool(TEXT("EndlessTile_Morning"), MorningTilePool);
    CollectPool(TEXT("EndlessTile_Amber_LU"), AmberTilePools[0]);
    CollectPool(TEXT("EndlessTile_Amber_LD"), AmberTilePools[1]);
    CollectPool(TEXT("EndlessTile_Amber_RU"), AmberTilePools[2]);
    CollectPool(TEXT("EndlessTile_Amber_RD"), AmberTilePools[3]);

    const int32 AmberTotal = AmberTilePools[0].Num() + AmberTilePools[1].Num()
        + AmberTilePools[2].Num() + AmberTilePools[3].Num();

    if (MorningTilePool.Num() > 0)
    {
        bEndlessTilesActive = true;
        bEndlessAmberMode = false;
        TileAdvanceM = MORNING_TILE_ADVANCE_M;
        TileSeed = 0;
        UE_LOG(LogTemp, Log, TEXT("EndlessTile pool ready (Morning): %d tiles, advance=%.4f m"),
            MorningTilePool.Num(), TileAdvanceM);
        UpdateEndlessTileWindow(0, true);
    }
    else if (AmberTotal > 0)
    {
        bEndlessTilesActive = true;
        bEndlessAmberMode = true;
        TileAdvanceM = AMBER_TILE_ADVANCE_M;
        const bool bIsFourSeasonsLevel = ActiveMapId == TEXT("coastal-corridor") || ActiveMapId == TEXT("four-seasons")
            || CurrentUeLevelShortName().Equals(TEXT("FourSeasons"), ESearchCase::IgnoreCase);
        TileSeed = bIsFourSeasonsLevel ? 53 : 23;
        // 黄金自检 cell -2..7 是否与 Python HighwayCurve(23, hills=True) 逐位一致
        static const int32 ExpectedTypes[10] = { 1, 2, 0, 1, 1, 3, 1, 2, 2, 0 }; // LD,RU,LU,LD,LD,RD,LD,RU,RU,LU
        bool bHashMatch = true;
        for (int32 k = 0; k < 10; ++k)
        {
            int32 S = 1, H = 1;
            HighwayCurveSigns(23, int64(k - 2), S, H);
            if (AmberTileTypeIndex(S, H) != ExpectedTypes[k])
            {
                bHashMatch = false;
            }
        }
        UE_LOG(LogTemp, Log, TEXT("EndlessTile pool ready (Amber): LU=%d LD=%d RU=%d RD=%d, advance=%.9f m, hash_check=%s"),
            AmberTilePools[0].Num(), AmberTilePools[1].Num(), AmberTilePools[2].Num(), AmberTilePools[3].Num(),
            TileAdvanceM, bHashMatch ? TEXT("OK") : TEXT("MISMATCH"));
        UpdateEndlessTileWindow(0, true);
    }
}

void ACareerBridgeGameMode::UpdateEndlessTileWindow(int64 NewBaseCell, bool bForce)
{
    if (!bEndlessTilesActive || TileAdvanceM <= 1.0)
    {
        return;
    }
    if (!bForce && NewBaseCell == CurrentBaseCell)
    {
        return;
    }

    const double OldShiftCm = CellShiftCm;
    CurrentBaseCell = NewBaseCell;
    CellShiftCm = double(CurrentBaseCell) * TileAdvanceM * 100.0;
    const double DeltaShiftCm = CellShiftCm - OldShiftCm;

    // 瓦片沿世界 X 轴重锚定，位姿、渲染实例和相机在同帧换到新原点。
    if (DeltaShiftCm != 0.0)
    {
        if (bPerfBench && !bForce)
        {
            ++PerfTileCrossingsThisTick;
        }
        bPendingCameraCutThisFrame = true;
        bTileRebasedThisFrame = true;
        const FVector RebaseOffset(-DeltaShiftCm, 0.0, 0.0);
        CarPosCm += RebaseOffset;
        SimTargetPosCm += RebaseOffset;
        CamPosCm += RebaseOffset;
        CamLookCm += RebaseOffset;
        SmoothedCamZ += RebaseOffset.Z;
        if (PlayerCar)
        {
            PlayerCar->AddActorWorldOffset(RebaseOffset, false, nullptr, ETeleportType::TeleportPhysics);
        }
        for (FTrafficCarActorSlot& Slot : TrafficPool)
        {
            // 插值缓存使用绝对世界坐标，只平移渲染实例。
            if (Slot.bVisible && Slot.BodyActor)
            {
                Slot.BodyActor->AddActorWorldOffset(RebaseOffset, false, nullptr, ETeleportType::TeleportPhysics);
            }
        }
        if (ChaseCamera)
        {
            ChaseCamera->AddActorWorldOffset(RebaseOffset, false, nullptr, ETeleportType::TeleportPhysics);
        }
        for (FSimPoseSample& Sample : PoseRing)
        {
            Sample.PosCm.X -= DeltaShiftCm;
        }
    }

    const double AdvanceCm = TileAdvanceM * 100.0;
    if (!bEndlessAmberMode)
    {
        // 尽量利用瓦片池向地平线延伸（4 瓦片时为 -1..+2，6 瓦片时为 -1..+4 = 前向 4–5 km），避免直道视野内弹出新瓦片。
        const int32 ActiveCount = FMath::Clamp(MorningTilePool.Num(), 0, 6);
        for (int32 i = 0; i < MorningTilePool.Num(); ++i)
        {
            if (i < ActiveCount)
            {
                const int32 Slot = i - 1;
                if (MorningTilePool[i].RootActor)
                {
                    MorningTilePool[i].RootActor->SetActorLocation(FVector(double(Slot) * AdvanceCm, 0.0, 0.0), false, nullptr, ETeleportType::TeleportPhysics);
                }
                SetTileInstanceHidden(MorningTilePool[i], false, bForce);
            }
            else
            {
                SetTileInstanceHidden(MorningTilePool[i], true, bForce);
            }
        }
    }
    else
    {
        // 暮金弯坡高速有 4 变体 × 4 份池化瓦片，前向延伸至 +3（3–4 km，完全藏在远山弯后）。
        int32 UsedCount[4] = { 0, 0, 0, 0 };
        for (int32 Slot = -1; Slot <= 3; ++Slot)
        {
            const int64 CellIdx = CurrentBaseCell + int64(Slot);
            int32 Side = 1, Hill = 1;
            HighwayCurveSigns(TileSeed, CellIdx, Side, Hill);
            const int32 TypeIdx = AmberTileTypeIndex(Side, Hill);
            const int32 PoolIdx = UsedCount[TypeIdx];
            if (AmberTilePools[TypeIdx].IsValidIndex(PoolIdx))
            {
                ++UsedCount[TypeIdx];
                FEndlessTileInstance& Tile = AmberTilePools[TypeIdx][PoolIdx];
                if (Tile.RootActor)
                {
                    Tile.RootActor->SetActorLocation(FVector(double(Slot) * AdvanceCm, 0.0, 0.0), false, nullptr, ETeleportType::TeleportPhysics);
                }
                SetTileInstanceHidden(Tile, false, bForce);
            }
        }
        for (int32 TypeIdx = 0; TypeIdx < 4; ++TypeIdx)
        {
            for (int32 i = UsedCount[TypeIdx]; i < AmberTilePools[TypeIdx].Num(); ++i)
            {
                SetTileInstanceHidden(AmberTilePools[TypeIdx][i], true, bForce);
            }
        }
    }
}

FCoastSplinePoint ACareerBridgeGameMode::SampleEndlessAnalytical(double StationM, double LateralM) const
{
    FCoastSplinePoint Out;
    Out.StationM = StationM;
    if (!bEndlessAmberMode)
    {
        Out.PosCm = CdToUeLocation(LateralM, StationM, 0.0);
        Out.YawDeg = 0.0;
        return Out;
    }

    const int64 CellIdx = FMath::FloorToInt64(StationM / CELL_LENGTH_M);
    const double Local = StationM - double(CellIdx) * CELL_LENGTH_M;
    const double T = FMath::Clamp(Local / CELL_LENGTH_M, 0.0, 1.0);
    int32 Side = 1, Hill = 1;
    HighwayCurveSigns(TileSeed, CellIdx, Side, Hill);

    const double B = HighwayBump(T);
    const double X = double(Side) * 60.0 * B;
    const double Z = 16.0 + double(Hill) * 12.0 * B;
    const int32 Row = FMath::Clamp(int32(Local), 0, 999);
    const double Frac = Local - double(Row);
    const double YTableVal = (AmberYTable.Num() == 1001)
        ? (AmberYTable[Row] * (1.0 - Frac) + AmberYTable[Row + 1] * Frac)
        : (Local * (TileAdvanceM / CELL_LENGTH_M));
    const double Y = double(CellIdx) * TileAdvanceM + YTableVal;

    const double D = HighwaySlope(T);
    const double Dx = double(Side) * 60.0 * D;
    const double Dz = double(Hill) * 12.0 * D;
    const double Dy = FMath::Sqrt(FMath::Max(1e-8, 1.0 - Dx * Dx - Dz * Dz));
    const double Horiz = FMath::Max(1e-8, FMath::Sqrt(Dx * Dx + Dy * Dy));
    const double Px = X + LateralM * Dy / Horiz;
    const double Py = Y - LateralM * Dx / Horiz;
    const double HeadingCd = FMath::RadiansToDegrees(FMath::Atan2(-Dx, Dy));

    Out.PosCm = CdToUeLocation(Px, Py, Z);
    Out.YawDeg = CdHeadingToUeYaw(HeadingCd);
    return Out;
}

void ACareerBridgeGameMode::ParseTrafficPacket(const TCHAR* Fields)
{
    LatestTrafficStates.Reset();
    TrafficSnapshotReceivedSec = FPlatformTime::Seconds();
    TCHAR* CountEnd = nullptr;
    const int32 Count = FCString::Strtoi(Fields, &CountEnd, 10);
    if (Count <= 0 || *CountEnd != TEXT('|'))
    {
        return;
    }

    const TCHAR* Cursor = CountEnd + 1;
    while (*Cursor && LatestTrafficStates.Num() < MAX_TRAFFIC_CARS)
    {
        const TCHAR* CarFields[13];
        int32 FieldCount = 1;
        CarFields[0] = Cursor;
        while (*Cursor && *Cursor != TEXT(';'))
        {
            if (*Cursor == TEXT(',') && FieldCount < UE_ARRAY_COUNT(CarFields))
            {
                CarFields[FieldCount++] = Cursor + 1;
            }
            ++Cursor;
        }
        if (FieldCount >= 9)
        {
            FTrafficCarState& State = LatestTrafficStates.AddDefaulted_GetRef();
            State.WorldPosCm = CdToUeLocation(FCString::Atod(CarFields[0]),
                FCString::Atod(CarFields[1]), FCString::Atod(CarFields[2]));
            State.Rot = FRotator(FCString::Atod(CarFields[4]),
                CdHeadingToUeYaw(FCString::Atod(CarFields[3])), FCString::Atod(CarFields[5]));
            State.SpeedMps = FCString::Atod(CarFields[6]);
            State.ModelIdx = FCString::Strtoi(CarFields[7], nullptr, 10);
            State.SkinIdx = FCString::Strtoi(CarFields[8], nullptr, 10);
            if (FieldCount >= 11)
            {
                State.bSigL = FCString::Strtoi(CarFields[9], nullptr, 10) != 0;
                State.bSigR = FCString::Strtoi(CarFields[10], nullptr, 10) != 0;
            }
            if (FieldCount >= 12)
            {
                State.bBraking = FCString::Strtoi(CarFields[11], nullptr, 10) != 0;
            }
            if (FieldCount >= 13)
            {
                State.TrafficId = FCString::Strtoi(CarFields[12], nullptr, 10);
            }
        }
        if (*Cursor == TEXT(';'))
        {
            ++Cursor;
        }
    }
}

void ACareerBridgeGameMode::PrewarmTrafficPool()
{
    for (int32 i = 0; i < MAX_TRAFFIC_CARS; ++i)
    {
        EnsureTrafficSlotModel(TrafficPool[i], i % 6);
    }
}

bool ACareerBridgeGameMode::IsAiXrayFresh() const
{
    return AiXray.bActive && (FPlatformTime::Seconds() - AiXray.RecvSec) < 1.5;
}

bool ACareerBridgeGameMode::IsAiGhostCompareFresh() const
{
    return AiGhostCompare.bActive && (FPlatformTime::Seconds() - AiGhostCompare.RecvSec) < 1.5;
}

bool ACareerBridgeGameMode::IsAiEvoFresh() const
{
    return AiEvoHud.bActive && (FPlatformTime::Seconds() - AiEvoHud.RecvSec) < 2.0;
}

bool ACareerBridgeGameMode::IsAiRaceFresh() const
{
    return AiRaceHud.bActive && (FPlatformTime::Seconds() - AiRaceHud.RecvSec) < 2.0;
}

bool ACareerBridgeGameMode::IsAiCoachFresh() const
{
    return AiCoachHud.bActive && (FPlatformTime::Seconds() - AiCoachHud.RecvSec) < 2.0;
}

void ACareerBridgeGameMode::ParseAiFleetPacket(const FString& Payload)
{
    LatestAiFleetStates.Reset();
    const FString Trimmed = Payload.TrimStartAndEnd();
    FString Head, Body;
    if (!Trimmed.Split(TEXT("|"), &Head, &Body))
    {
        AiFleetRecvSec = -10.0;
        return;
    }
    const int32 Count = FCString::Atoi(*Head.TrimStartAndEnd());
    if (Count <= 0 || Body.IsEmpty())
    {
        AiFleetRecvSec = -10.0;
        return;
    }
    TArray<FString> Entries;
    Body.ParseIntoArray(Entries, TEXT(";"), true);
    for (const FString& Entry : Entries)
    {
        if (LatestAiFleetStates.Num() >= MAX_AI_FLEET_CARS) break;
        TArray<FString> F;
        Entry.ParseIntoArray(F, TEXT(","), false);
        if (F.Num() < 11) continue;
        FAiFleetCarState St;
        St.SlotId = FCString::Atoi(*F[0]);
        St.WorldPosCm = CdToUeLocation(FCString::Atod(*F[1]), FCString::Atod(*F[2]), FCString::Atod(*F[3]));
        const double Hdg = FCString::Atod(*F[4]);
        const double Pitch = FCString::Atod(*F[5]);
        const double Roll = FCString::Atod(*F[6]);
        St.Rot = FRotator(Pitch, CdHeadingToUeYaw(Hdg), -Roll);
        St.SpeedMps = FCString::Atod(*F[7]);
        St.SteerDeg = FCString::Atod(*F[8]);
        St.Role = FCString::Atoi(*F[9]);
        St.SkinIdx = FCString::Atoi(*F[10]);
        if (F.Num() >= 12) St.Label = F[11];
        LatestAiFleetStates.Add(MoveTemp(St));
    }
    AiFleetRecvSec = FPlatformTime::Seconds();
}

void ACareerBridgeGameMode::ParseAiMarkPacket(const FString& Payload)
{
    AiGateMarkers.Reset();
    const FString Trimmed = Payload.TrimStartAndEnd();
    FString Head, Body;
    if (!Trimmed.Split(TEXT("|"), &Head, &Body))
    {
        AiGateMarkersRecvSec = -10.0;
        return;
    }
    const int32 Count = FCString::Atoi(*Head.TrimStartAndEnd());
    if (Count <= 0 || Body.IsEmpty())
    {
        AiGateMarkersRecvSec = -10.0;
        return;
    }
    TArray<FString> Entries;
    Body.ParseIntoArray(Entries, TEXT(";"), true);
    for (const FString& Entry : Entries)
    {
        if (AiGateMarkers.Num() >= 4) break;
        TArray<FString> F;
        Entry.ParseIntoArray(F, TEXT(","), false);
        if (F.Num() < 6) continue;
        FAiGateMarker Mk;
        Mk.Kind = FCString::Atoi(*F[0]);
        Mk.WorldPosCm = CdToUeLocation(FCString::Atod(*F[1]), FCString::Atod(*F[2]), FCString::Atod(*F[3]));
        Mk.YawDeg = CdHeadingToUeYaw(FCString::Atod(*F[4]));
        Mk.DistM = FCString::Atod(*F[5]);
        if (F.Num() >= 7) Mk.Label = F[6];
        AiGateMarkers.Add(MoveTemp(Mk));
    }
    AiGateMarkersRecvSec = FPlatformTime::Seconds();
}

void ACareerBridgeGameMode::ParseAiEvoPacket(const FString& Payload)
{
    const FString Trimmed = Payload.TrimStartAndEnd();
    if (Trimmed.IsEmpty() || Trimmed == TEXT("0"))
    {
        AiEvoHud.bActive = false;
        AiEvoHud.RecvSec = -10.0;
        return;
    }
    TSharedPtr<FJsonObject> Obj;
    const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Trimmed);
    if (!FJsonSerializer::Deserialize(Reader, Obj) || !Obj.IsValid())
    {
        return;
    }
    AiEvoHud.bActive = true;
    Obj->TryGetNumberField(TEXT("generation"), AiEvoHud.Generation);
    Obj->TryGetNumberField(TEXT("alive"), AiEvoHud.Alive);
    Obj->TryGetNumberField(TEXT("total"), AiEvoHud.Total);
    Obj->TryGetNumberField(TEXT("lead_m"), AiEvoHud.LeadM);
    Obj->TryGetNumberField(TEXT("record_m"), AiEvoHud.RecordM);
    Obj->TryGetNumberField(TEXT("delta_m"), AiEvoHud.DeltaM);
    Obj->TryGetNumberField(TEXT("target_m"), AiEvoHud.TargetM);
    Obj->TryGetNumberField(TEXT("speed_mult"), AiEvoHud.SpeedMult);
    Obj->TryGetBoolField(TEXT("paused"), AiEvoHud.bPaused);
    Obj->TryGetStringField(TEXT("challenge_id"), AiEvoHud.ChallengeId);
    Obj->TryGetStringField(TEXT("challenge_title"), AiEvoHud.ChallengeTitle);
    Obj->TryGetBoolField(TEXT("challenge_cleared"), AiEvoHud.bChallengeCleared);
    Obj->TryGetStringField(TEXT("banner"), AiEvoHud.Banner);
    Obj->TryGetNumberField(TEXT("total_steps"), AiEvoHud.TotalSteps);
    Obj->TryGetNumberField(TEXT("solver_issues"), AiEvoHud.SolverIssues);
    AiEvoHud.RecvSec = FPlatformTime::Seconds();
}

void ACareerBridgeGameMode::ParseAiRacePacket(const FString& Payload)
{
    const FString Trimmed = Payload.TrimStartAndEnd();
    if (Trimmed.IsEmpty() || Trimmed == TEXT("0"))
    {
        AiRaceHud.bActive = false;
        AiRaceHud.RecvSec = -10.0;
        return;
    }
    TSharedPtr<FJsonObject> Obj;
    const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Trimmed);
    if (!FJsonSerializer::Deserialize(Reader, Obj) || !Obj.IsValid())
    {
        return;
    }
    AiRaceHud.bActive = true;
    Obj->TryGetBoolField(TEXT("finished"), AiRaceHud.bFinished);
    Obj->TryGetNumberField(TEXT("elapsed_s"), AiRaceHud.ElapsedS);
    Obj->TryGetNumberField(TEXT("target_m"), AiRaceHud.TargetM);
    Obj->TryGetStringField(TEXT("scenario_name"), AiRaceHud.ScenarioName);
    Obj->TryGetStringField(TEXT("focus_label"), AiRaceHud.FocusLabel);
    Obj->TryGetBoolField(TEXT("auto_director"), AiRaceHud.bAutoDirector);
    Obj->TryGetStringField(TEXT("banner"), AiRaceHud.Banner);
    Obj->TryGetNumberField(TEXT("solver_issues"), AiRaceHud.SolverIssues);
    AiRaceHud.Standings.Reset();
    if (const TArray<TSharedPtr<FJsonValue>>* Arr = nullptr;
        Obj->TryGetArrayField(TEXT("standings"), Arr) && Arr)
    {
        for (const TSharedPtr<FJsonValue>& Val : *Arr)
        {
            const TSharedPtr<FJsonObject>* RowObj = nullptr;
            if (!Val.IsValid() || !Val->TryGetObject(RowObj) || !RowObj || !RowObj->IsValid()) continue;
            FAiGpStandingRow Row;
            (*RowObj)->TryGetNumberField(TEXT("rank"), Row.Rank);
            (*RowObj)->TryGetStringField(TEXT("name"), Row.Name);
            (*RowObj)->TryGetNumberField(TEXT("skin_idx"), Row.SkinIdx);
            (*RowObj)->TryGetNumberField(TEXT("distance_m"), Row.DistanceM);
            (*RowObj)->TryGetNumberField(TEXT("gap_m"), Row.GapM);
            (*RowObj)->TryGetNumberField(TEXT("speed_kmh"), Row.SpeedKmh);
            (*RowObj)->TryGetNumberField(TEXT("collisions"), Row.Collisions);
            (*RowObj)->TryGetNumberField(TEXT("overtakes"), Row.Overtakes);
            (*RowObj)->TryGetBoolField(TEXT("finished"), Row.bFinished);
            (*RowObj)->TryGetBoolField(TEXT("focused"), Row.bFocused);
            AiRaceHud.Standings.Add(MoveTemp(Row));
        }
    }
    AiRaceHud.RecvSec = FPlatformTime::Seconds();
}

void ACareerBridgeGameMode::ParseAiCoachPacket(const FString& Payload)
{
    const FString Trimmed = Payload.TrimStartAndEnd();
    if (Trimmed.IsEmpty() || Trimmed == TEXT("0"))
    {
        AiCoachHud.bActive = false;
        AiCoachHud.RecvSec = -10.0;
        return;
    }
    TArray<FString> Parts;
    Trimmed.ParseIntoArray(Parts, TEXT("|"), false);
    if (Parts.Num() < 5 || FCString::Atoi(*Parts[0]) <= 0)
    {
        AiCoachHud.bActive = false;
        AiCoachHud.RecvSec = -10.0;
        return;
    }
    AiCoachHud.bActive = true;
    AiCoachHud.CmdCode = FCString::Atoi(*Parts[1]);
    AiCoachHud.bInplaceTeaching = FCString::Atoi(*Parts[2]) != 0;
    AiCoachHud.BufferedFrames = FCString::Atoi(*Parts[3]);
    AiCoachHud.Intent = Parts[4];
    AiCoachHud.RecvSec = FPlatformTime::Seconds();
}

void ACareerBridgeGameMode::ParseAdRefPacket(const FString& Payload)
{
    AdsRefWorldPtsCm.Reset();
    const FString Trimmed = Payload.TrimStartAndEnd();
    FString Head, Body;
    if (!Trimmed.Split(TEXT("|"), &Head, &Body))
    {
        AdsRefRecvSec = -10.0;
        return;
    }
    const int32 Count = FCString::Atoi(*Head.TrimStartAndEnd());
    if (Count <= 0 || Body.IsEmpty())
    {
        AdsRefRecvSec = -10.0;
        return;
    }
    TArray<FString> Entries;
    Body.ParseIntoArray(Entries, TEXT(";"), true);
    for (const FString& Entry : Entries)
    {
        if (AdsRefWorldPtsCm.Num() >= 40) break;
        TArray<FString> Coords;
        Entry.ParseIntoArray(Coords, TEXT(","), true);
        if (Coords.Num() >= 3)
        {
            AdsRefWorldPtsCm.Add(CdToUeLocation(
                FCString::Atod(*Coords[0]),
                FCString::Atod(*Coords[1]),
                FCString::Atod(*Coords[2])));
        }
    }
    AdsRefRecvSec = FPlatformTime::Seconds();
}

void ACareerBridgeGameMode::UpdateAiFleetVisuals(float DeltaSeconds)
{
    static const FName PaintColorName(TEXT("PaintColor"));
    static const FLinearColor RaceLiveries[6] = {
        FLinearColor(0.92f, 0.14f, 0.14f, 1.0f), // 竞速红
        FLinearColor(0.06f, 0.44f, 0.94f, 1.0f), // 海湾蓝
        FLinearColor(0.10f, 0.78f, 0.44f, 1.0f), // 翡翠绿
        FLinearColor(0.96f, 0.68f, 0.10f, 1.0f), // 琥珀金
        FLinearColor(0.68f, 0.24f, 0.92f, 1.0f), // 电光紫
        FLinearColor(0.92f, 0.94f, 0.98f, 1.0f), // 钛银白
    };
    const double Now = FPlatformTime::Seconds();
    const bool bShowFleet = (RacePhaseCode == 1 || RacePhaseCode == 2 || RacePhaseCode == 3)
        && LatestAiFleetStates.Num() > 0 && (Now - AiFleetRecvSec) <= 2.0;
    if (!bShowFleet && !bAnyAiFleetVisible)
    {
        return;
    }
    const double Dt = FMath::Clamp(double(DeltaSeconds), 0.0005, 0.05);
    const FVector ViewPosCm = bCamInitialized ? CamPosCm : CarPosCm;
    const double SmoothAlpha = 1.0 - FMath::Exp(-24.0 * Dt);
    const bool bArenaPaused = (RacePhaseCode == 3) || (AiArenaMode == TEXT("live_evo") && AiEvoHud.bPaused);
    const double SpeedMult = (AiArenaMode == TEXT("live_evo") && IsAiEvoFresh())
        ? FMath::Clamp(AiEvoHud.SpeedMult, 1.0, 4.0)
        : 1.0;
    // 60 Hz 视觉子步下的轻量速度前馈，消除 1x/2x/4x 倍速跟随滞后与帧间阶梯感
    const double LeadSec = (!bArenaPaused && RacePhaseCode == 2)
        ? FMath::Clamp(Now - AiFleetRecvSec, 0.0, 0.035) + 0.010
        : 0.0;

    // 按固定 SlotId 映射到专属渲染池槽位，杜绝领跑易主或淘汰消失引发的槽位错位飞车
    const FAiFleetCarState* SlotState[MAX_AI_FLEET_CARS];
    for (int32 i = 0; i < MAX_AI_FLEET_CARS; ++i)
    {
        SlotState[i] = nullptr;
    }
    if (bShowFleet)
    {
        for (const FAiFleetCarState& St : LatestAiFleetStates)
        {
            const int32 PoolIdx = (St.SlotId >= 0 && St.SlotId < MAX_AI_FLEET_CARS) ? St.SlotId : INDEX_NONE;
            if (PoolIdx != INDEX_NONE && SlotState[PoolIdx] == nullptr)
            {
                SlotState[PoolIdx] = &St;
            }
            else
            {
                for (int32 k = 0; k < MAX_AI_FLEET_CARS; ++k)
                {
                    if (SlotState[k] == nullptr)
                    {
                        SlotState[k] = &St;
                        break;
                    }
                }
            }
        }
    }

    bool bAnyFleetVisNow = false;
    for (int32 i = 0; i < MAX_AI_FLEET_CARS; ++i)
    {
        FTrafficCarActorSlot& Slot = AiFleetPool[i];
        const FAiFleetCarState* StPtr = SlotState[i];
        if (!bShowFleet || StPtr == nullptr)
        {
            if (Slot.BodyActor && !Slot.BodyActor->IsHidden())
            {
                Slot.BodyActor->SetActorHiddenInGame(true);
            }
            Slot.bVisible = false;
            Slot.bPoseValid = false;
            continue;
        }
        bAnyFleetVisNow = true;
        const FAiFleetCarState& St = *StPtr;
        if (!Slot.BodyActor)
        {
            EnsureTrafficSlotModel(Slot, (St.Role == 4) ? (St.SkinIdx % 6) : 1);
        }
        if (!Slot.BodyActor) continue;

        FLinearColor TargetPaint = RaceLiveries[FMath::Abs(St.SkinIdx) % 6];
        if (St.Role == 0) TargetPaint = FLinearColor(0.06f, 0.84f, 0.92f, 1.0f);       // 演化探索车：电光青
        else if (St.Role == 1) TargetPaint = FLinearColor(0.98f, 0.74f, 0.12f, 1.0f);  // 领跑车：耀金
        else if (St.Role == 2) TargetPaint = FLinearColor(0.96f, 0.16f, 0.14f, 1.0f);  // 淘汰车：珊瑚红
        else if (St.Role == 3) TargetPaint = FLinearColor(0.84f, 0.88f, 0.96f, 1.0f);  // 上代冠军：金属银

        const int32 PaintCode = St.Role * 16 + (FMath::Abs(St.SkinIdx) % 6);
        if (Slot.AppliedSkinIdx != PaintCode)
        {
            for (UMaterialInstanceDynamic* Mid : Slot.PaintMIDs)
            {
                if (Mid) Mid->SetVectorParameterValue(PaintColorName, TargetPaint);
            }
            Slot.AppliedSkinIdx = PaintCode;
        }

        const FQuat TargetQ = St.Rot.Quaternion();
        const FVector TargetPos = (St.Role != 2 && LeadSec > 0.0)
            ? (St.WorldPosCm + St.Rot.Vector() * (St.SpeedMps * 100.0 * SpeedMult * LeadSec))
            : St.WorldPosCm;
        const bool bIdentityChanged = (Slot.LastTrafficId != St.SlotId);
        const bool bJump = !Slot.bPoseValid || bIdentityChanged
            || FVector::DistSquared(Slot.SmoothedWorldPosCm, St.WorldPosCm) > 1500.0 * 1500.0;
        Slot.LastTrafficId = St.SlotId;
        if (bJump)
        {
            Slot.SmoothedWorldPosCm = St.WorldPosCm;
            Slot.SmoothedQuat = TargetQ;
            Slot.bPoseValid = true;
        }
        else if (!bArenaPaused)
        {
            Slot.SmoothedWorldPosCm = FMath::Lerp(Slot.SmoothedWorldPosCm, TargetPos, SmoothAlpha);
            Slot.SmoothedQuat = FQuat::Slerp(Slot.SmoothedQuat, TargetQ, SmoothAlpha).GetNormalized();
        }
        const FVector RenderPos = Slot.SmoothedWorldPosCm - FVector(CellShiftCm, 0.0, 0.0);
        const ETeleportType Teleport = (bJump || bTileRebasedThisFrame)
            ? ETeleportType::TeleportPhysics : ETeleportType::None;
        Slot.BodyActor->SetActorLocationAndRotation(RenderPos, Slot.SmoothedQuat.Rotator(), false, nullptr, Teleport);
        if (Slot.BodyActor->IsHidden())
        {
            Slot.BodyActor->SetActorHiddenInGame(false);
        }
        Slot.bVisible = true;
        if (!bArenaPaused)
        {
            Slot.WheelSpinDeg = FMath::Fmod(
                Slot.WheelSpinDeg - (St.SpeedMps * SpeedMult / FMath::Max(0.15, Slot.WheelRadiusM)) * (180.0 / PI) * Dt,
                360.0);
        }
        const double ViewDistSq = FVector::DistSquared(RenderPos, ViewPosCm);
        if (ViewDistSq <= FMath::Square(14000.0))
        {
            for (int32 w = 0; w < 4; ++w)
            {
                if (Slot.WheelComps[w])
                {
                    const double Steer = (w < 2) ? St.SteerDeg : 0.0;
                    Slot.WheelComps[w]->SetRelativeRotation(FRotator(Slot.WheelSpinDeg, Steer, 0.0));
                }
            }
        }
        if (!St.Label.IsEmpty() && CareerWorldCallouts.Num() < 12 && ViewDistSq <= FMath::Square(22000.0))
        {
            FCareerWorldCallout Tag;
            Tag.WorldPosCm = RenderPos + FVector(0.0, 0.0, 195.0);
            Tag.Title = St.Label;
            Tag.Subtitle = (St.Role == 2) ? TEXT("失控淘汰") : FString::Printf(TEXT("%.0f km/h"), FMath::Abs(St.SpeedMps) * 3.6);
            Tag.AccentColor = TargetPaint;
            Tag.DistanceAheadM = FVector::Dist(RenderPos, CarPosCm) / 100.0;
            Tag.bPrimary = (St.Role == 4 || St.Role == 3);
            CareerWorldCallouts.Add(MoveTemp(Tag));
        }
    }
    bAnyAiFleetVisible = bAnyFleetVisNow;
}

void ACareerBridgeGameMode::ParseAiGhostPacket(const FString& Payload)
{
    const FString Trimmed = Payload.TrimStartAndEnd();
    if (Trimmed.IsEmpty() || Trimmed == TEXT("0"))
    {
        AiGhostCompare.bActive = false;
        AiGhostCompare.RecvSec = -10.0;
        return;
    }
    TArray<FString> Tokens;
    Trimmed.ParseIntoArrayWS(Tokens);
    if (Tokens.Num() < 5 || FCString::Atoi(*Tokens[0]) <= 0)
    {
        AiGhostCompare.bActive = false;
        AiGhostCompare.RecvSec = -10.0;
        return;
    }
    AiGhostCompare.bActive = true;
    AiGhostCompare.DeltaM = FCString::Atof(*Tokens[1]);
    AiGhostCompare.EndedFlag = FCString::Atoi(*Tokens[2]);
    AiGhostCompare.EndedDistM = FCString::Atof(*Tokens[3]);
    AiGhostCompare.DemoFrames = FCString::Atoi(*Tokens[4]);
    FString Label;
    for (int32 I = 5; I < Tokens.Num(); ++I)
    {
        if (!Label.IsEmpty()) Label += TEXT(" ");
        Label += Tokens[I];
    }
    AiGhostCompare.Label = Label.IsEmpty() ? TEXT("幽灵对手") : Label;
    AiGhostCompare.RecvSec = FPlatformTime::Seconds();
}

void ACareerBridgeGameMode::ParseAiXrayPacket(const FString& Payload)
{
    const FString Trimmed = Payload.TrimStartAndEnd();
    if (Trimmed.IsEmpty() || Trimmed == TEXT("0"))
    {
        AiXray.bActive = false;
        AiXray.ModeFlag = 0;
        AiXray.RecvSec = -10.0;
        return;
    }
    TArray<FString> Tokens;
    Trimmed.ParseIntoArrayWS(Tokens);
    if (Tokens.Num() < 21)
    {
        AiXray.bActive = false;
        AiXray.RecvSec = -10.0;
        return;
    }
    const int32 ModeFlag = FCString::Atoi(*Tokens[0]);
    if (ModeFlag <= 0)
    {
        AiXray.bActive = false;
        AiXray.ModeFlag = 0;
        AiXray.RecvSec = -10.0;
        return;
    }
    AiXray.bActive = true;
    AiXray.RecvSec = FPlatformTime::Seconds();
    AiXray.ModeFlag = ModeFlag;
    AiXray.Steer = FCString::Atof(*Tokens[1]);
    AiXray.Accel = FCString::Atof(*Tokens[2]);
    AiXray.SpeedKph = FCString::Atof(*Tokens[3]);
    AiXray.AsphaltMu = FCString::Atof(*Tokens[4]);
    AiXray.MinTtc = FCString::Atof(*Tokens[5]);
    AiXray.FrontGaps[0] = FCString::Atof(*Tokens[6]);
    AiXray.FrontGaps[1] = FCString::Atof(*Tokens[7]);
    AiXray.FrontGaps[2] = FCString::Atof(*Tokens[8]);
    AiXray.RearGaps[0] = FCString::Atof(*Tokens[9]);
    AiXray.RearGaps[1] = FCString::Atof(*Tokens[10]);
    AiXray.RearGaps[2] = FCString::Atof(*Tokens[11]);
    AiXray.RewardTerms[0] = FCString::Atof(*Tokens[12]);
    AiXray.RewardTerms[1] = FCString::Atof(*Tokens[13]);
    AiXray.RewardTerms[2] = FCString::Atof(*Tokens[14]);
    AiXray.RewardTerms[3] = FCString::Atof(*Tokens[15]);
    AiXray.RewardTerms[4] = FCString::Atof(*Tokens[16]);
    AiXray.Curvatures[0] = FCString::Atof(*Tokens[17]);
    AiXray.Curvatures[1] = FCString::Atof(*Tokens[18]);
    AiXray.Curvatures[2] = FCString::Atof(*Tokens[19]);
    AiXray.DaggerFrames = FCString::Atoi(*Tokens[20]);
    FString Tail;
    for (int32 I = 21; I < Tokens.Num(); ++I)
    {
        if (!Tail.IsEmpty()) Tail += TEXT(" ");
        Tail += Tokens[I];
    }
    FString LeftLbl, RightSc;
    if (Tail.Split(TEXT("|"), &LeftLbl, &RightSc))
    {
        AiXray.Label = LeftLbl;
        AiXray.ScenarioName = RightSc;
    }
    else
    {
        AiXray.Label = Tail;
        AiXray.ScenarioName = ActiveMapName;
    }
}

void ACareerBridgeGameMode::ParseAdTrajPacket(const FString& Payload)
{
    AdsTrajWorldPtsCm.Reset();
    const FString Trimmed = Payload.TrimStartAndEnd();
    FString Head, Body;
    if (!Trimmed.Split(TEXT("|"), &Head, &Body))
    {
        AdsTrajRecvSec = -10.0;
        return;
    }
    TArray<FString> HeadToks;
    Head.ParseIntoArrayWS(HeadToks);
    if (HeadToks.Num() < 2)
    {
        AdsTrajRecvSec = -10.0;
        return;
    }
    AdsTrajMode = FMath::Clamp(FCString::Atoi(*HeadToks[0]), 0, 2);
    const int32 Count = FCString::Atoi(*HeadToks[1]);
    if (Count <= 0 || Body.IsEmpty())
    {
        AdsTrajRecvSec = -10.0;
        return;
    }
    TArray<FString> Entries;
    Body.ParseIntoArray(Entries, TEXT(";"), true);
    for (const FString& Entry : Entries)
    {
        if (AdsTrajWorldPtsCm.Num() >= 28)
        {
            break;
        }
        TArray<FString> Coords;
        Entry.ParseIntoArray(Coords, TEXT(","), true);
        if (Coords.Num() >= 3)
        {
            AdsTrajWorldPtsCm.Add(CdToUeLocation(
                FCString::Atod(*Coords[0]),
                FCString::Atod(*Coords[1]),
                FCString::Atod(*Coords[2])));
        }
    }
    AdsTrajRecvSec = FPlatformTime::Seconds();
}

void ACareerBridgeGameMode::ParseAdObsPacket(const FString& Payload, bool bPerception)
{
    TArray<FAdsObstacleVisual>& TargetArr = bPerception ? AdsPercBoxes : AdsObstacles;
    double& TargetSec = bPerception ? AdsPercRecvSec : AdsObsRecvSec;
    TargetArr.Reset();
    const FString Trimmed = Payload.TrimStartAndEnd();
    FString Head, Body;
    if (!Trimmed.Split(TEXT("|"), &Head, &Body))
    {
        TargetSec = -10.0;
        return;
    }
    const int32 Count = FCString::Atoi(*Head.TrimStartAndEnd());
    if (Count <= 0 || Body.IsEmpty())
    {
        TargetSec = -10.0;
        return;
    }
    TArray<FString> Entries;
    Body.ParseIntoArray(Entries, TEXT(";"), true);
    for (const FString& Entry : Entries)
    {
        if (TargetArr.Num() >= 32)
        {
            break;
        }
        TArray<FString> Fields;
        Entry.ParseIntoArray(Fields, TEXT(","), true);
        if (Fields.Num() >= 8)
        {
            FAdsObstacleVisual Vis;
            Vis.WorldPosCm = CdToUeLocation(
                FCString::Atod(*Fields[0]),
                FCString::Atod(*Fields[1]),
                FCString::Atod(*Fields[2]));
            Vis.YawDeg = CdHeadingToUeYaw(FCString::Atod(*Fields[3]));
            // Fields[4]=half_w(m), Fields[5]=half_l(m), Fields[6]=height(m)
            Vis.SizeCm = FVector(
                FMath::Max(30.0, FCString::Atod(*Fields[5]) * 200.0),
                FMath::Max(30.0, FCString::Atod(*Fields[4]) * 200.0),
                FMath::Max(30.0, FCString::Atod(*Fields[6]) * 100.0));
            Vis.Kind = bPerception ? 3 : FCString::Atoi(*Fields[7]);
            TargetArr.Add(Vis);
        }
    }
    TargetSec = FPlatformTime::Seconds();
}

void ACareerBridgeGameMode::ParseAdPredPacket(const FString& Payload)
{
    AdsPredLines.Reset();
    const FString Trimmed = Payload.TrimStartAndEnd();
    FString Head, Body;
    if (!Trimmed.Split(TEXT("|"), &Head, &Body))
    {
        AdsPredRecvSec = -10.0;
        return;
    }
    const int32 Count = FCString::Atoi(*Head.TrimStartAndEnd());
    if (Count <= 0 || Body.IsEmpty())
    {
        AdsPredRecvSec = -10.0;
        return;
    }
    TArray<FString> Tracks;
    Body.ParseIntoArray(Tracks, TEXT(";"), true);
    for (const FString& Tr : Tracks)
    {
        if (AdsPredLines.Num() >= 8)
        {
            break;
        }
        TArray<FString> Toks;
        Tr.ParseIntoArray(Toks, TEXT(":"), true);
        if (Toks.Num() < 2)
        {
            continue;
        }
        FAdsPredLine Line;
        Line.bThreat = FCString::Atoi(*Toks[0]) != 0;
        TArray<FString> PtStrs;
        Toks[1].ParseIntoArray(PtStrs, TEXT("/"), true);
        for (const FString& Ps : PtStrs)
        {
            TArray<FString> C;
            Ps.ParseIntoArray(C, TEXT(","), true);
            if (C.Num() >= 3)
            {
                Line.WorldPtsCm.Add(CdToUeLocation(FCString::Atod(*C[0]), FCString::Atod(*C[1]), FCString::Atod(*C[2])));
            }
        }
        if (Line.WorldPtsCm.Num() >= 2)
        {
            AdsPredLines.Add(MoveTemp(Line));
        }
    }
    AdsPredRecvSec = FPlatformTime::Seconds();
}

void ACareerBridgeGameMode::UpdateAdsDebugVisuals()
{
    const double Now = FPlatformTime::Seconds();
    const bool bHasTraj = (Now - AdsTrajRecvSec) <= 2.0 && AdsTrajWorldPtsCm.Num() >= 2;
    const bool bHasRef = (Now - AdsRefRecvSec) <= 3.0 && AdsRefWorldPtsCm.Num() >= 2;
    const bool bHasMarks = (Now - AiGateMarkersRecvSec) <= 2.5 && AiGateMarkers.Num() > 0;
    const bool bHasObs = (Now - AdsObsRecvSec) <= 2.5 && AdsObstacles.Num() > 0;
    const bool bHasPerc = (Now - AdsPercRecvSec) <= 2.0 && AdsPercBoxes.Num() > 0;
    const bool bHasPred = (Now - AdsPredRecvSec) <= 2.0 && AdsPredLines.Num() > 0;
    if ((!bHasTraj && !bHasRef && !bHasMarks && !bHasObs && !bHasPerc && !bHasPred) || !MarkerCubeMesh || !MarkerCylinderMesh || !MarkerBaseMat)
    {
        if (bAnyAdsDebugVisible)
        {
            for (UStaticMeshComponent* Comp : AdsDebugComps)
            {
                if (Comp && Comp->IsVisible())
                {
                    Comp->SetVisibility(false, false);
                }
            }
            bAnyAdsDebugVisible = false;
        }
        return;
    }
    bAnyAdsDebugVisible = true;

    if (!AdsDebugRoot)
    {
        FActorSpawnParameters Params;
        Params.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
        AdsDebugRoot = GetWorld()->SpawnActor<AActor>(AActor::StaticClass(), FVector::ZeroVector, FRotator::ZeroRotator, Params);
        if (AdsDebugRoot)
        {
            USceneComponent* RootScene = NewObject<USceneComponent>(AdsDebugRoot, TEXT("AdsDebugRootComp"));
            RootScene->SetMobility(EComponentMobility::Movable);
            AdsDebugRoot->SetRootComponent(RootScene);
            RootScene->RegisterComponent();
        }
    }
    if (!AdsDebugRoot)
    {
        return;
    }

    int32 Used = 0;
    auto AcquireAdsPiece = [&](bool bCyl, const FVector& LocCm, const FRotator& Rot, const FVector& SizeCm,
                               const FLinearColor& Col, float Gain, const FLinearColor& Tint)
    {
        UStaticMesh* Mesh = bCyl ? MarkerCylinderMesh.Get() : MarkerCubeMesh.Get();
        UStaticMeshComponent* Comp = nullptr;
        UMaterialInstanceDynamic* Mid = nullptr;
        if (Used < AdsDebugComps.Num())
        {
            Comp = AdsDebugComps[Used];
            Mid = AdsDebugMIDs[Used];
        }
        else
        {
            Comp = NewObject<UStaticMeshComponent>(AdsDebugRoot);
            Comp->SetMobility(EComponentMobility::Movable);
            Comp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
            Comp->SetCastShadow(false);
            Comp->SetCanEverAffectNavigation(false);
            Comp->bReceivesDecals = false;
            Comp->SetupAttachment(AdsDebugRoot->GetRootComponent());
            Comp->RegisterComponent();
            Mid = UMaterialInstanceDynamic::Create(MarkerBaseMat, AdsDebugRoot);
            Comp->SetMaterial(0, Mid);
            AdsDebugComps.Add(Comp);
            AdsDebugMIDs.Add(Mid);
        }
        ++Used;
        if (!Comp || !Mid)
        {
            return;
        }
        if (Comp->GetStaticMesh() != Mesh)
        {
            Comp->SetStaticMesh(Mesh);
            Comp->SetMaterial(0, Mid);
        }
        Comp->SetWorldLocationAndRotation(LocCm, Rot, false, nullptr, ETeleportType::TeleportPhysics);
        Comp->SetWorldScale3D(SizeCm / 100.0);
        Mid->SetVectorParameterValue(TEXT("LampColor"), Col);
        Mid->SetScalarParameterValue(TEXT("LampGain"), Gain);
        Mid->SetVectorParameterValue(TEXT("LensTint"), Tint);
        if (!Comp->IsVisible())
        {
            Comp->SetVisibility(true, false);
        }
    };

    const FVector ShiftCm(CellShiftCm, 0.0, 0.0);
    if (bHasTraj)
    {
        const FLinearColor TrajCol = (AdsTrajMode == 2)
            ? FLinearColor(0.98f, 0.24f, 0.18f, 1.0f)
            : (AdsTrajMode == 1 ? FLinearColor(1.0f, 0.68f, 0.12f, 1.0f) : FLinearColor(0.14f, 0.92f, 0.56f, 1.0f));
        for (int32 i = 0; i + 1 < AdsTrajWorldPtsCm.Num(); ++i)
        {
            const FVector P0 = AdsTrajWorldPtsCm[i] - ShiftCm + FVector(0.0, 0.0, 18.0);
            const FVector P1 = AdsTrajWorldPtsCm[i + 1] - ShiftCm + FVector(0.0, 0.0, 18.0);
            const FVector Delta = P1 - P0;
            const double Len = Delta.Size();
            if (Len < 12.0)
            {
                continue;
            }
            const FVector MidPt = 0.5 * (P0 + P1);
            const FRotator SegRot = Delta.Rotation();
            const float AlphaGain = FMath::Lerp(2.8f, 1.1f, float(i) / float(FMath::Max(1, AdsTrajWorldPtsCm.Num() - 1)));
            AcquireAdsPiece(false, MidPt, SegRot, FVector(Len + 14.0, 92.0, 6.0), TrajCol, AlphaGain, TrajCol * 0.25f);
        }
    }

    if (bHasObs)
    {
        for (const FAdsObstacleVisual& Ob : AdsObstacles)
        {
            const FVector Loc = Ob.WorldPosCm - ShiftCm + FVector(0.0, 0.0, Ob.SizeCm.Z * 0.5);
            const FRotator Rot(0.0, Ob.YawDeg, 0.0);
            if (Ob.Kind == 0)
            {
                // 锥桶：安全橙圆柱标
                AcquireAdsPiece(true, Loc, Rot, FVector(Ob.SizeCm.Y, Ob.SizeCm.Y, Ob.SizeCm.Z),
                    FLinearColor(1.0f, 0.38f, 0.06f, 1.0f), 2.4f, FLinearColor(0.35f, 0.10f, 0.02f, 1.0f));
            }
            else if (Ob.Kind == 1)
            {
                // 水马/施工护栏：警示红琥珀
                AcquireAdsPiece(false, Loc, Rot, Ob.SizeCm,
                    FLinearColor(0.98f, 0.20f, 0.12f, 1.0f), 1.9f, FLinearColor(0.24f, 0.06f, 0.04f, 1.0f));
            }
            else
            {
                // 静止故障/停放车体包络框
                AcquireAdsPiece(false, Loc, Rot, Ob.SizeCm,
                    FLinearColor(0.28f, 0.62f, 0.98f, 1.0f), 1.5f, FLinearColor(0.08f, 0.14f, 0.24f, 1.0f));
            }
        }
    }

    if (bHasPerc)
    {
        for (const FAdsObstacleVisual& Pb : AdsPercBoxes)
        {
            // 在被感知目标上方放置青色追踪指示标，避免与实体网格重叠遮挡
            const FVector Loc = Pb.WorldPosCm - ShiftCm + FVector(0.0, 0.0, Pb.SizeCm.Z + 38.0);
            const FRotator Rot(0.0, Pb.YawDeg, 0.0);
            AcquireAdsPiece(false, Loc, Rot, FVector(FMath::Max(80.0, Pb.SizeCm.X * 0.85), FMath::Max(80.0, Pb.SizeCm.Y * 0.85), 10.0),
                FLinearColor(0.12f, 0.88f, 0.98f, 1.0f), 2.6f, FLinearColor(0.04f, 0.20f, 0.26f, 1.0f));
        }
    }

    if (bHasPred)
    {
        for (const FAdsPredLine& Line : AdsPredLines)
        {
            const FLinearColor PredCol = Line.bThreat
                ? FLinearColor(1.0f, 0.28f, 0.14f, 1.0f)
                : FLinearColor(0.18f, 0.78f, 1.0f, 1.0f);
            for (int32 i = 0; i + 1 < Line.WorldPtsCm.Num(); ++i)
            {
                const FVector P0 = Line.WorldPtsCm[i] - ShiftCm + FVector(0.0, 0.0, 26.0);
                const FVector P1 = Line.WorldPtsCm[i + 1] - ShiftCm + FVector(0.0, 0.0, 26.0);
                const FVector Delta = P1 - P0;
                const double Len = Delta.Size();
                if (Len < 12.0)
                {
                    continue;
                }
                AcquireAdsPiece(false, 0.5 * (P0 + P1), Delta.Rotation(), FVector(Len, 36.0, 5.0),
                    PredCol, Line.bThreat ? 2.8f : 1.7f, PredCol * 0.22f);
            }
        }
    }

    // 玩家原地示范发光青色参考走线 (ADREF)
    if (bHasRef)
    {
        const FLinearColor RefCol(0.08f, 0.92f, 1.0f, 1.0f);
        for (int32 i = 0; i + 1 < AdsRefWorldPtsCm.Num(); ++i)
        {
            const FVector P0 = AdsRefWorldPtsCm[i] - ShiftCm + FVector(0.0, 0.0, 18.0);
            const FVector P1 = AdsRefWorldPtsCm[i + 1] - ShiftCm + FVector(0.0, 0.0, 18.0);
            const FVector Delta = P1 - P0;
            const double Len = Delta.Size();
            if (Len < 12.0 || Len > 6000.0) continue;
            AcquireAdsPiece(false, 0.5 * (P0 + P1), Delta.Rotation(), FVector(Len + 10.0, 62.0, 5.0),
                RefCol, 2.4f, RefCol * 0.25f);
        }
    }

    // 3D 演化历史纪录光门与课题终点龙门 (AIMARK)
    if (bHasMarks)
    {
        for (const FAiGateMarker& Mk : AiGateMarkers)
        {
            const FVector Center = Mk.WorldPosCm - ShiftCm;
            const FRotator GateRot(0.0, Mk.YawDeg, 0.0);
            const FVector RightDir = FRotator(0.0, Mk.YawDeg + 90.0, 0.0).Vector();
            const FLinearColor GateCol = (Mk.Kind == 1)
                ? FLinearColor(1.0f, 0.76f, 0.14f, 1.0f)   // 课题终点：耀金
                : FLinearColor(0.14f, 0.94f, 0.68f, 1.0f); // 历史纪录：翡翠青
            // 两侧发光柱 + 顶部跨路光梁 + 地面光带（双车道盘山图自动收窄防穿山壁）
            const double GateHalfW = (ActiveMapId == TEXT("mountain-touge")) ? 510.0 : 710.0;
            const double BeamLen = GateHalfW * 2.0 + 40.0;
            const double StripLen = GateHalfW * 2.0 - 60.0;
            AcquireAdsPiece(true, Center - RightDir * GateHalfW + FVector(0.0, 0.0, 290.0), GateRot,
                FVector(42.0, 42.0, 580.0), GateCol, 2.8f, GateCol * 0.28f);
            AcquireAdsPiece(true, Center + RightDir * GateHalfW + FVector(0.0, 0.0, 290.0), GateRot,
                FVector(42.0, 42.0, 580.0), GateCol, 2.8f, GateCol * 0.28f);
            AcquireAdsPiece(false, Center + FVector(0.0, 0.0, 560.0), GateRot,
                FVector(46.0, BeamLen, 42.0), GateCol, 3.0f, GateCol * 0.30f);
            AcquireAdsPiece(false, Center + FVector(0.0, 0.0, 12.0), GateRot,
                FVector(110.0, StripLen, 8.0), GateCol, 2.2f, GateCol * 0.22f);
            if (!Mk.Label.IsEmpty() && CareerWorldCallouts.Num() < 12)
            {
                FCareerWorldCallout Tag;
                Tag.WorldPosCm = Center + FVector(0.0, 0.0, 650.0);
                Tag.Title = Mk.Label;
                Tag.Subtitle = (Mk.Kind == 1) ? TEXT("冲过即通关") : TEXT("突破即刷纪录");
                Tag.AccentColor = GateCol;
                Tag.DistanceAheadM = FVector::Dist(Center, CarPosCm) / 100.0;
                Tag.bPrimary = true;
                CareerWorldCallouts.Add(MoveTemp(Tag));
            }
        }
    }

    for (int32 i = Used; i < AdsDebugComps.Num(); ++i)
    {
        if (AdsDebugComps[i] && AdsDebugComps[i]->IsVisible())
        {
            AdsDebugComps[i]->SetVisibility(false, false);
        }
    }
}

void ACareerBridgeGameMode::TickOfflineCameraCapture(float DeltaSeconds)
{
    (void)DeltaSeconds;
    if (CaptureCameraDir.IsEmpty() || !PlayerCar || !bBridgeConnected)
    {
        return;
    }
    const double Now = FPlatformTime::Seconds();
    if (Now < CaptureNextSec)
    {
        return;
    }
    CaptureNextSec = Now + (1.0 / FMath::Max(1.0, CaptureFps));

    if (!FrontCaptureRT)
    {
        IFileManager::Get().MakeDirectory(*CaptureCameraDir, true);
        FrontCaptureRT = NewObject<UTextureRenderTarget2D>(this);
        FrontCaptureRT->RenderTargetFormat = RTF_RGBA8;
        FrontCaptureRT->InitAutoFormat(640, 360);
        FrontCaptureRT->bAutoGenerateMips = false;
        FrontCaptureRT->UpdateResourceImmediate(true);
    }
    if (!FrontCaptureComp)
    {
        FrontCaptureComp = NewObject<USceneCaptureComponent2D>(PlayerCar, TEXT("AdsFrontCameraCapture"));
        FrontCaptureComp->SetupAttachment(PlayerCar->GetRootComponent());
        FrontCaptureComp->SetRelativeLocation(FVector(155.0, 0.0, 128.0));
        FrontCaptureComp->SetRelativeRotation(FRotator(-2.0, 0.0, 0.0));
        FrontCaptureComp->FOVAngle = 78.0f;
        FrontCaptureComp->CaptureSource = ESceneCaptureSource::SCS_FinalColorLDR;
        FrontCaptureComp->bCaptureEveryFrame = false;
        FrontCaptureComp->bCaptureOnMovement = false;
        FrontCaptureComp->bAlwaysPersistRenderingState = true;
        FrontCaptureComp->ShowFlags.SetEyeAdaptation(true);
        FrontCaptureComp->PostProcessBlendWeight = 1.0f;
        bool bCopiedPP = false;
        for (TActorIterator<APostProcessVolume> It(GetWorld()); It; ++It)
        {
            if (APostProcessVolume* PPV = *It; PPV && PPV->bEnabled && PPV->bUnbound)
            {
                FrontCaptureComp->PostProcessSettings = PPV->Settings;
                bCopiedPP = true;
                break;
            }
        }
        if (!bCopiedPP)
        {
            FPostProcessSettings& PP = FrontCaptureComp->PostProcessSettings;
            PP.bOverride_AutoExposureMethod = true;
            PP.AutoExposureMethod = AEM_Manual;
            PP.bOverride_AutoExposureApplyPhysicalCameraExposure = true;
            PP.AutoExposureApplyPhysicalCameraExposure = true;
            PP.bOverride_CameraISO = true;
            PP.CameraISO = 100.0f;
            PP.bOverride_CameraShutterSpeed = true;
            PP.CameraShutterSpeed = 125.0f;
            PP.bOverride_DepthOfFieldFstop = true;
            PP.DepthOfFieldFstop = 2.75f;
            PP.bOverride_AutoExposureBias = true;
            PP.AutoExposureBias = 1.35f;
        }
        FrontCaptureComp->TextureTarget = FrontCaptureRT;
        FrontCaptureComp->RegisterComponent();
    }
    if (!FrontCaptureComp || !FrontCaptureRT)
    {
        return;
    }
    FrontCaptureComp->CaptureScene();
    FTextureRenderTargetResource* RtRes = FrontCaptureRT->GameThread_GetRenderTargetResource();
    if (!RtRes)
    {
        return;
    }
    TArray<FColor> Pixels;
    if (!RtRes->ReadPixels(Pixels) || Pixels.Num() != 640 * 360)
    {
        return;
    }
    for (FColor& Px : Pixels)
    {
        Px.A = 255;
    }
    TArray64<uint8> PngBytes;
    FImageUtils::PNGCompressImageArray(640, 360, TArrayView64<const FColor>(Pixels.GetData(), Pixels.Num()), PngBytes);

    ++CaptureFrameIdx;
    const FString Stem = FString::Printf(TEXT("frame_%06d"), CaptureFrameIdx);
    const FString PngPath = FPaths::Combine(CaptureCameraDir, Stem + TEXT(".png"));
    const FString JsonPath = FPaths::Combine(CaptureCameraDir, Stem + TEXT(".json"));
    FFileHelper::SaveArrayToFile(PngBytes, *PngPath);

    const FString MetaJson = FString::Printf(
        TEXT("{\"frame\":%d,\"sim_time\":%.4f,\"pos_cm\":[%.2f,%.2f,%.2f],\"rot_deg\":[%.2f,%.2f,%.2f],")
        TEXT("\"speed_kph\":%.2f,\"steer_deg\":%.2f,\"throttle\":%.3f,\"brake\":%.3f,\"gear\":%d,\"traffic_count\":%d}\n"),
        CaptureFrameIdx, LatestSimTime, CarPosCm.X + CellShiftCm, CarPosCm.Y, CarPosCm.Z,
        CarRot.Pitch, CarRot.Yaw, CarRot.Roll, CarSpeedKph, FrontSteerDegTarget, SimThrottle, SimBrake, CarGear, LatestTrafficStates.Num());
    FFileHelper::SaveStringToFile(MetaJson, *JsonPath, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
}

void ACareerBridgeGameMode::ParseGhostPacket(const TCHAR* Fields)
{
    const TCHAR* Parts[12];
    int32 NumParts = 0;
    const TCHAR* Cursor = Fields;
    while (*Cursor && NumParts < UE_ARRAY_COUNT(Parts))
    {
        while (*Cursor && FChar::IsWhitespace(*Cursor))
        {
            ++Cursor;
        }
        if (!*Cursor)
        {
            break;
        }
        Parts[NumParts++] = Cursor;
        while (*Cursor && !FChar::IsWhitespace(*Cursor))
        {
            ++Cursor;
        }
    }
    if (NumParts < 1 || FCString::Atoi(Parts[0]) == 0)
    {
        bGhostVisible = false;
        bGhostPoseValid = false;
        return;
    }
    if (NumParts < 10)
    {
        return;
    }
    const double Wx = FCString::Atod(Parts[1]);
    const double Wy = FCString::Atod(Parts[2]);
    const double Wz = FCString::Atod(Parts[3]);
    const double Heading = FCString::Atod(Parts[4]);
    const double Pitch = FCString::Atod(Parts[5]);
    const double Roll = FCString::Atod(Parts[6]);
    const double SteerDeg = FCString::Atod(Parts[7]);
    const double SpeedMps = FCString::Atod(Parts[8]);
    FString DesignToken(Parts[9]);
    DesignToken.TrimStartAndEndInline();
    if (!FMath::IsFinite(Wx) || !FMath::IsFinite(Wy) || !FMath::IsFinite(Wz))
    {
        return;
    }
    GhostTargetWorldPosCm = CdToUeLocation(Wx, Wy, Wz);
    GhostTargetQuat = FRotator(Pitch, CdHeadingToUeYaw(Heading), Roll).Quaternion();
    GhostSteerDeg = FMath::IsFinite(SteerDeg) ? SteerDeg : 0.0;
    GhostSpeedMps = FMath::IsFinite(SpeedMps) ? SpeedMps : 0.0;
    GhostDesignId = DesignToken;
    bGhostVisible = true;
}

void ACareerBridgeGameMode::EnsureGhostVisual(const FString& DesignId)
{
    const FString TargetId = DesignId.IsEmpty() ? TEXT("gr86-2022-premium-6mt") : DesignId;
    if (GhostBodyActor && LoadedGhostDesignId == TargetId)
    {
        return;
    }
    const FVehicleVisualAsset* Spec = VehicleCatalog.Find(TargetId);
    if (!Spec)
    {
        Spec = VehicleCatalog.Find(TEXT("gr86-2022-premium-6mt"));
    }
    if (!Spec)
    {
        return;
    }
    UStaticMesh* BodyMesh = LoadCachedMesh(Spec->BodyMeshPath);
    if (!BodyMesh)
    {
        return;
    }
    if (!GhostTranslucentMid)
    {
        if (UMaterialInterface* GlassBase = LoadObject<UMaterialInterface>(
                nullptr, TEXT("/Game/CoastSprint/Vehicles/Materials/M_CarGlass_Clear.M_CarGlass_Clear")))
        {
            GhostTranslucentMid = UMaterialInstanceDynamic::Create(GlassBase, this);
            if (GhostTranslucentMid)
            {
                GhostTranslucentMid->SetVectorParameterValue(TEXT("TintColor"), FLinearColor(0.28f, 0.85f, 1.0f, 1.0f));
                GhostTranslucentMid->SetVectorParameterValue(TEXT("BaseColor"), FLinearColor(0.28f, 0.85f, 1.0f, 1.0f));
                GhostTranslucentMid->SetScalarParameterValue(TEXT("Opacity"), 0.36f);
            }
        }
    }
    if (!GhostBodyActor)
    {
        FActorSpawnParameters Params;
        Params.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
        GhostBodyActor = GetWorld()->SpawnActor<AStaticMeshActor>(
            AStaticMeshActor::StaticClass(), FVector::ZeroVector, FRotator::ZeroRotator, Params);
        if (!GhostBodyActor)
        {
            return;
        }
        GhostBodyActor->SetActorHiddenInGame(true);
    }
    UStaticMeshComponent* BodyComp = GhostBodyActor->GetStaticMeshComponent();
    BodyComp->SetMobility(EComponentMobility::Movable);
    BodyComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
    BodyComp->SetGenerateOverlapEvents(false);
    BodyComp->SetCastShadow(false);
    BodyComp->SetCullDistance(32000.0f);
    BodyComp->SetStaticMesh(BodyMesh);
    if (GhostTranslucentMid)
    {
        const int32 NumMats = BodyComp->GetNumMaterials();
        for (int32 i = 0; i < NumMats; ++i)
        {
            BodyComp->SetMaterial(i, GhostTranslucentMid);
        }
    }
    static const TCHAR* GhostWheelNames[4] = {
        TEXT("GhostWheelFL"), TEXT("GhostWheelFR"), TEXT("GhostWheelRL"), TEXT("GhostWheelRR")
    };
    GhostWheelRadiusM = FMath::Max(0.15, Spec->WheelRadiusM);
    for (int32 w = 0; w < 4; ++w)
    {
        if (!GhostWheelComps[w])
        {
            UStaticMeshComponent* Wheel = NewObject<UStaticMeshComponent>(GhostBodyActor, GhostWheelNames[w]);
            Wheel->SetMobility(EComponentMobility::Movable);
            Wheel->SetCollisionEnabled(ECollisionEnabled::NoCollision);
            Wheel->SetGenerateOverlapEvents(false);
            Wheel->SetCastShadow(false);
            Wheel->SetupAttachment(GhostBodyActor->GetRootComponent());
            Wheel->RegisterComponent();
            GhostWheelComps[w] = Wheel;
        }
        UStaticMesh* WheelMesh = LoadCachedMesh(Spec->WheelMeshPaths[w]);
        GhostWheelComps[w]->SetStaticMesh(WheelMesh);
        GhostWheelComps[w]->SetRelativeLocation(Spec->WheelHubsCm[w]);
        if (GhostTranslucentMid)
        {
            const int32 NumMats = GhostWheelComps[w]->GetNumMaterials();
            for (int32 i = 0; i < NumMats; ++i)
            {
                GhostWheelComps[w]->SetMaterial(i, GhostTranslucentMid);
            }
        }
    }
    LoadedGhostDesignId = TargetId;
}

void ACareerBridgeGameMode::UpdateGhostVisual(float DeltaSeconds)
{
    const bool bShouldShow = bGhostVisible && (RacePhaseCode == 1 || RacePhaseCode == 2 || RacePhaseCode == 3);
    if (!bShouldShow)
    {
        if (GhostBodyActor && !GhostBodyActor->IsHidden())
        {
            GhostBodyActor->SetActorHiddenInGame(true);
        }
        return;
    }
    EnsureGhostVisual(GhostDesignId);
    if (!GhostBodyActor)
    {
        return;
    }
    const double Dt = FMath::Clamp(double(DeltaSeconds), 0.0005, 0.05);
    if (!bGhostPoseValid || FVector::DistSquared(GhostSmoothedWorldPosCm, GhostTargetWorldPosCm) > 2500.0 * 2500.0)
    {
        GhostSmoothedWorldPosCm = GhostTargetWorldPosCm;
        GhostSmoothedQuat = GhostTargetQuat;
        bGhostPoseValid = true;
    }
    else if (RacePhaseCode != 3)
    {
        const double Alpha = 1.0 - FMath::Exp(-Dt / 0.030);
        GhostSmoothedWorldPosCm = FMath::Lerp(GhostSmoothedWorldPosCm, GhostTargetWorldPosCm, Alpha);
        GhostSmoothedQuat = FQuat::Slerp(GhostSmoothedQuat, GhostTargetQuat, Alpha).GetNormalized();
    }
    const FVector RenderPosCm = GhostSmoothedWorldPosCm - FVector(CellShiftCm, 0.0, 0.0);
    GhostBodyActor->SetActorLocationAndRotation(RenderPosCm, GhostSmoothedQuat.Rotator(), false, nullptr, ETeleportType::None);
    if (GhostBodyActor->IsHidden())
    {
        GhostBodyActor->SetActorHiddenInGame(false);
    }
    if (RacePhaseCode != 3)
    {
        GhostWheelSpinDeg = FMath::Fmod(GhostWheelSpinDeg - (GhostSpeedMps / GhostWheelRadiusM) * (180.0 / PI) * Dt, 360.0);
        const FVector ViewPosCm = bCamInitialized ? CamPosCm : CarPosCm;
        if (FVector::DistSquared(RenderPosCm, ViewPosCm) <= FMath::Square(16000.0))
        {
            for (int32 w = 0; w < 4; ++w)
            {
                if (GhostWheelComps[w])
                {
                    const double Steer = (w < 2) ? GhostSteerDeg : 0.0;
                    GhostWheelComps[w]->SetRelativeRotation(FRotator(GhostWheelSpinDeg, Steer, 0.0));
                }
            }
        }
    }
}

void ACareerBridgeGameMode::EnsureTrafficSlotModel(FTrafficCarActorSlot& Slot, int32 ModelIdx)
{
    static const TCHAR* TrafficDesignIds[] = {
        TEXT("coastal-hatch"),
        TEXT("subaru-wrx-sti"),
        TEXT("club-coupe"),
        TEXT("game-tuned"),
        TEXT("coastal-gt"),
        TEXT("porsche-930"),
    };
    static const TCHAR* WheelNames[] = {
        TEXT("TrafficWheelFL"), TEXT("TrafficWheelFR"), TEXT("TrafficWheelRL"), TEXT("TrafficWheelRR")
    };

    const FVehicleVisualAsset* Spec = VehicleCatalog.Find(TrafficDesignIds[ModelIdx]);
    if (!Spec)
    {
        Spec = VehicleCatalog.Find(TEXT("gr86-2022-premium-6mt"));
    }
    if (!Spec)
    {
        return;
    }
    UStaticMesh* BodyMesh = LoadCachedMesh(Spec->BodyMeshPath);
    UStaticMesh* WheelMeshes[4];
    for (int32 w = 0; w < 4; ++w)
    {
        WheelMeshes[w] = LoadCachedMesh(Spec->WheelMeshPaths[w]);
    }

    FActorSpawnParameters Params;
    Params.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
    Slot.BodyActor = GetWorld()->SpawnActor<AStaticMeshActor>(AStaticMeshActor::StaticClass(),
        FVector::ZeroVector, FRotator::ZeroRotator, Params);
    if (!Slot.BodyActor)
    {
        return;
    }
    if (bPerfBench)
    {
        ++PerfTrafficSpawns;
    }
    Slot.AppliedSkinIdx = 0;
    Slot.BodyActor->SetActorHiddenInGame(true);
    UStaticMeshComponent* BodyComp = Slot.BodyActor->GetStaticMeshComponent();
    BodyComp->SetMobility(EComponentMobility::Movable);
    BodyComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
    BodyComp->SetGenerateOverlapEvents(false);
    BodyComp->SetCastShadow(false);
    BodyComp->SetCullDistance(32000.0f);
    BodyComp->SetStaticMesh(BodyMesh);
    FitVehicleLamps(BodyComp, Slot.Lamps, *Spec, false);

    auto CollectPaint = [&Slot](UStaticMeshComponent* Comp)
    {
        const TArray<FName> Slots = Comp->GetMaterialSlotNames();
        for (int32 MaterialIdx = 0; MaterialIdx < Slots.Num(); ++MaterialIdx)
        {
            const FString Name = Slots[MaterialIdx].ToString().ToLower().Replace(TEXT(" "), TEXT("")).Replace(TEXT("_"), TEXT(""));
            if (Name.Contains(TEXT("bodypaint")) || Name == TEXT("paint"))
            {
                if (UMaterialInstanceDynamic* Mid = Comp->CreateAndSetMaterialInstanceDynamic(MaterialIdx))
                {
                    Mid->SetVectorParameterValue(TEXT("PaintColor"), TrafficPaintColors[0]);
                    Slot.PaintMIDs.Add(Mid);
                }
            }
        }
    };
    CollectPaint(BodyComp);
    Slot.WheelRadiusM = FMath::Max(0.15, Spec->WheelRadiusM);
    for (int32 w = 0; w < 4; ++w)
    {
        UStaticMeshComponent* Wheel = NewObject<UStaticMeshComponent>(Slot.BodyActor, WheelNames[w]);
        Wheel->SetMobility(EComponentMobility::Movable);
        Wheel->SetCollisionEnabled(ECollisionEnabled::NoCollision);
        Wheel->SetGenerateOverlapEvents(false);
        Wheel->SetCastShadow(false);
        Wheel->SetCullDistance(14000.0f);
        Wheel->SetStaticMesh(WheelMeshes[w]);
        Wheel->SetupAttachment(Slot.BodyActor->GetRootComponent());
        Wheel->SetRelativeLocation(Spec->WheelHubsCm[w]);
        CollectPaint(Wheel);
        Wheel->RegisterComponent();
        Slot.WheelComps[w] = Wheel;
    }
}

void ACareerBridgeGameMode::UpdateTrafficVisuals(float DeltaSeconds)
{
    static const FName PaintColorName(TEXT("PaintColor"));
    const bool bShowTraffic = (RacePhaseCode == 1 || RacePhaseCode == 2 || RacePhaseCode == 3 || RacePhaseCode == 4)
        && LatestTrafficStates.Num() > 0;
    if (!bShowTraffic && !bAnyTrafficVisible)
    {
        return;
    }
    const double Dt = FMath::Clamp(double(DeltaSeconds), 0.0005, 0.05);
    const float PosAlpha = 1.0f - FMath::Exp(-18.0f * float(Dt));
    const FVector ViewPosCm = bCamInitialized ? CamPosCm : CarPosCm;
    const double Now = GetWorld()->GetTimeSeconds();
    // 推进两次 TRAF 之间的显示位置，补偿跟随滤波的延迟。暂停时停止外推。
    const double LeadSec = RacePhaseCode == 2
        ? FMath::Clamp(FPlatformTime::Seconds() - TrafficSnapshotReceivedSec, 0.0, 0.050) + 0.025
        : 0.0;

    // NPC 自动打灯判定（夜间/暴雨/降雨/低阳/冬雪，或单车进入地下隧道自动亮起远近光与鲜红示宽尾灯！）
    const bool bEnvDarkForNpc = WeatherState.bActive
        && (WeatherState.NightFactor > 0.18f || WeatherState.StormIntensity > 0.18f
            || WeatherState.RainIntensity > 0.18f || WeatherState.SunPitch > -16.0f
            || WeatherState.SnowCoverage > 0.45f);
    const bool bEnvNightNpc = WeatherState.bActive && (WeatherState.NightFactor > 0.35f || WeatherState.StormIntensity > 0.30f);
    const float TargetNpcHeadGain = bEnvDarkForNpc ? (bEnvNightNpc ? 5.2f : 3.4f) : 0.85f;
    const float TargetNpcTailGain = bEnvDarkForNpc ? (bEnvNightNpc ? 1.35f : 0.85f) : 0.24f;
    if (NpcHeadLampMat && !FMath::IsNearlyEqual(AppliedNpcHeadGain, TargetNpcHeadGain, 0.05f))
    {
        NpcHeadLampMat->SetScalarParameterValue(TEXT("LampGain"), TargetNpcHeadGain);
        AppliedNpcHeadGain = TargetNpcHeadGain;
    }
    if (NpcTailLampMat && !FMath::IsNearlyEqual(AppliedNpcTailGain, TargetNpcTailGain, 0.05f))
    {
        NpcTailLampMat->SetScalarParameterValue(TEXT("LampGain"), TargetNpcTailGain);
        AppliedNpcTailGain = TargetNpcTailGain;
    }

    struct FNpcBeamCandidate
    {
        double DistSq = 0.0;
        FVector PosCm = FVector::ZeroVector;
        FQuat Quat = FQuat::Identity;
        bool bInTunnel = false;
    };
    TArray<FNpcBeamCandidate, TInlineAllocator<MAX_TRAFFIC_CARS>> NpcBeamCandidates;

    bool bAnyVisNow = false;
    for (int32 i = 0; i < MAX_TRAFFIC_CARS; ++i)
    {
        FTrafficCarActorSlot& Slot = TrafficPool[i];
        if (bShowTraffic && i < LatestTrafficStates.Num())
        {
            bAnyVisNow = true;
            const FTrafficCarState& St = LatestTrafficStates[i];
            if (!Slot.BodyActor)
            {
                EnsureTrafficSlotModel(Slot, St.ModelIdx);
            }
            if (!Slot.BodyActor) continue;
            const int32 Skin = WrapIndex(St.SkinIdx, 0, UE_ARRAY_COUNT(TrafficPaintColors));
            const bool bSkinChanged = Slot.AppliedSkinIdx != Skin;
            const bool bTrafficIdentityChanged = Slot.LastSourceModelIdx != St.ModelIdx || bSkinChanged;
            Slot.LastSourceModelIdx = St.ModelIdx;
            if (bSkinChanged)
            {
                for (UMaterialInstanceDynamic* Mid : Slot.PaintMIDs)
                {
                    Mid->SetVectorParameterValue(PaintColorName, TrafficPaintColors[Skin]);
                }
                Slot.AppliedSkinIdx = Skin;
            }

            const FQuat TargetQuat = St.Rot.Quaternion();
            const FVector TargetPos = St.WorldPosCm + St.Rot.Vector() * (St.SpeedMps * 100.0 * LeadSec);
            const bool bNewId = St.TrafficId != INDEX_NONE && St.TrafficId != Slot.LastTrafficId;
            const bool bJump = !Slot.bPoseValid || bNewId
                || FVector::DistSquared(St.WorldPosCm, Slot.SmoothedWorldPosCm) > 640000.0;
            Slot.LastTrafficId = St.TrafficId;
            // TRAF encodes recycling through model/skin and a discontinuous world position.
            if (bPerfBench && (!Slot.bVisible || (bTrafficIdentityChanged && bJump)))
            {
                ++PerfTrafficRecyclesThisTick;
            }
            if (bJump)
            {
                Slot.SmoothedWorldPosCm = St.WorldPosCm;
                Slot.SmoothedQuat = TargetQuat;
                Slot.bPoseValid = true;
            }
            else
            {
                Slot.SmoothedWorldPosCm = FMath::Lerp(Slot.SmoothedWorldPosCm, TargetPos, double(PosAlpha));
                Slot.SmoothedQuat = FQuat::Slerp(Slot.SmoothedQuat, TargetQuat, PosAlpha).GetNormalized();
            }

            FVector RenderPosCm = Slot.SmoothedWorldPosCm;
            RenderPosCm.X -= CellShiftCm;
            const ETeleportType Teleport = bJump || bTileRebasedThisFrame
                ? ETeleportType::TeleportPhysics : ETeleportType::None;
            Slot.BodyActor->SetActorLocationAndRotation(RenderPosCm, Slot.SmoothedQuat, false, nullptr, Teleport);
            if (!Slot.bVisible)
            {
                Slot.BodyActor->SetActorHiddenInGame(false);
                Slot.bVisible = true;
            }

            if (RacePhaseCode == 2)
            {
                const double OmegaDeg = (St.SpeedMps / FMath::Max(0.15, Slot.WheelRadiusM)) * (180.0 / PI);
                Slot.WheelSpinDeg = FMath::Fmod(Slot.WheelSpinDeg + OmegaDeg * Dt, 360.0);
            }
            const double ViewDistSq = FVector::DistSquared(RenderPosCm, ViewPosCm);
            const bool bNpcInTunnel = (bCachedIsMetroMap && RenderPosCm.Z < -380.0);
            if ((bEnvDarkForNpc || bNpcInTunnel) && ViewDistSq <= FMath::Square(15000.0))
            {
                NpcBeamCandidates.Add({ ViewDistSq, RenderPosCm, Slot.SmoothedQuat, bNpcInTunnel });
            }
            uint8 LampState = LampsVisible;
            if (ViewDistSq <= FMath::Square(45000.0))
            {
                const uint8 Signals = (St.bSigL ? LampsLeft : 0) | (St.bSigR ? LampsRight : 0);
                if (Slot.SignalMask != Signals || bJump)
                {
                    Slot.SignalMask = Signals;
                    Slot.SignalStartedAt = Now;
                }
                const bool bBlinkOn = Signals != 0 && FMath::Fmod((Now - Slot.SignalStartedAt) * 1.65, 1.0) < 0.50;
                LampState |= (St.bBraking ? LampsBrake : 0) | (bBlinkOn ? Signals : 0);
            }
            else
            {
                Slot.SignalMask = 0;
            }
            ApplyLampState(Slot.BodyActor->GetStaticMeshComponent(), Slot.Lamps, LampState);
            if (!bEnvDarkForNpc && bNpcInTunnel && NpcHeadLampMat)
            {
                // 白天仅进入隧道的个别 NPC 车同样保持明亮头灯
                if (AppliedNpcHeadGain < 3.0f)
                {
                    NpcHeadLampMat->SetScalarParameterValue(TEXT("LampGain"), 3.8f);
                    AppliedNpcHeadGain = 3.8f;
                }
            }

            if (RacePhaseCode != 2 || ViewDistSq > FMath::Square(14000.0))
            {
                continue;
            }
            const FQuat SpinQ = FRotator(-Slot.WheelSpinDeg, 0.0, 0.0).Quaternion();
            for (int32 w = 0; w < 4; ++w)
            {
                if (Slot.WheelComps[w])
                {
                    Slot.WheelComps[w]->SetRelativeRotation(SpinQ);
                }
            }
        }
        else
        {
            if (Slot.BodyActor && Slot.bVisible)
            {
                Slot.BodyActor->SetActorHiddenInGame(true);
                Slot.bVisible = false;
            }
            Slot.bPoseValid = false;
            Slot.SignalMask = 0;
        }
    }
    bAnyTrafficVisible = bAnyVisNow;

    // 为距离玩家最近的 4 辆昏暗/隧道内 NPC 车分配真实无阴影前照光束（仅在参数变化时更新光强/色温避免每帧重建光照代理）
    EnsureDynamicLightPools();
    NpcBeamCandidates.Sort([](const FNpcBeamCandidate& A, const FNpcBeamCandidate& B) { return A.DistSq < B.DistSq; });
    for (int32 b = 0; b < NpcHeadLights.Num(); ++b)
    {
        USpotLightComponent* Spot = NpcHeadLights[b];
        if (!Spot) continue;
        if (bShowTraffic && b < NpcBeamCandidates.Num())
        {
            const FNpcBeamCandidate& C = NpcBeamCandidates[b];
            const FVector FwdVec = C.Quat.GetForwardVector();
            const FVector UpVec = C.Quat.GetUpVector();
            const FVector LampWorldPos = C.PosCm + FwdVec * 220.0 + UpVec * 68.0;
            const FRotator LampWorldRot = (C.Quat * FRotator(-3.2, 0.0, 0.0).Quaternion()).Rotator();
            Spot->SetWorldLocationAndRotation(LampWorldPos, LampWorldRot);
            const bool bCoolTone = (bEnvNightNpc || C.bInTunnel);
            const float Cd = bCoolTone ? 420000.0f : 240000.0f;
            const int8 ToneKey = bCoolTone ? 1 : 0;
            if (!FMath::IsNearlyEqual(NpcHeadLightAppliedCd[b], Cd, 10.0f))
            {
                Spot->SetIntensity(Cd);
                NpcHeadLightAppliedCd[b] = Cd;
            }
            if (NpcHeadLightAppliedTone[b] != ToneKey)
            {
                Spot->SetLightColor(bCoolTone
                    ? FLinearColor(0.95f, 0.98f, 1.00f)
                    : FLinearColor(1.00f, 0.94f, 0.82f));
                NpcHeadLightAppliedTone[b] = ToneKey;
            }
            if (!Spot->IsVisible())
            {
                Spot->SetVisibility(true);
            }
        }
        else if (Spot->IsVisible())
        {
            Spot->SetVisibility(false);
        }
    }
}

void ACareerBridgeGameMode::OptimizeSceneActors()
{
    UWorld* World = GetWorld();
    if (!World)
    {
        return;
    }
    const FMapAtmosphereProfile Profile = GetMapAtmosphereProfile(ActiveMapId);
    const FString LevelMapName = World->GetMapName();
    bCachedIsTougeMap = (ActiveMapId == TEXT("mountain-touge")) || LevelMapName.Contains(TEXT("MountainTouge"));
    bCachedIsMetroMap = (ActiveMapId == TEXT("metro-interchange")) || LevelMapName.Contains(TEXT("MetroInterchange"));
    bAppliedSunCastShadow = true;
    constexpr float CoastPlanetTopDropKm = 0.5f;
    bool bCoastPlanetTopLowered = false;
    ActiveSunLight = nullptr;
    ActiveSkyAtmosphere = nullptr;
    ActiveHeightFog = nullptr;
    ActiveVolumetricCloud = nullptr;
    ActiveVolumetricCloudMID = nullptr;
    CloudPlanetOffsetKm = 0.0f;
    LastCloudStorm = -1.0f;
    LastCloudBottomKm = -1.0f;
    LastCloudHeightKm = -1.0f;
    LastCloudCoverage = -99.0f;
    LastCloudDensity = -1.0f;
    LastCloudFlash = -1.0f;
    CalibratedSkyLights.Reset();
    for (TActorIterator<AActor> It(World); It; ++It)
    {
        AActor* Act = *It;
        if (!Act) continue;

        if (ASkyLight* Sky = Cast<ASkyLight>(Act))
        {
            if (USkyLightComponent* SkyComp = Sky->GetLightComponent())
            {
                const bool bDynamicSky = true;
                // 三大旗舰世界统一启用分帧实时天光捕获（零 34ms 卡顿，全局动态天时/夜幕丝滑过渡）
                SkyComp->SetRealTimeCapture(bDynamicSky);
                SkyComp->CubemapResolution = bDynamicSky ? 128 : 512;
                const float CalibratedIntensity = SkyComp->Intensity * Profile.SkyLiftScale;
                CalibratedSkyLights.Emplace(TWeakObjectPtr<USkyLightComponent>(SkyComp), CalibratedIntensity);
                const float SkyCompensation = QualityPresetIdx == 2 ? 1.0f : 1.08f;
                SkyComp->SetIntensity(FMath::Clamp(CalibratedIntensity * SkyCompensation, 1.2f, 7.5f));
                if (Profile.SkyColorNeutralize > 0.01f)
                {
                    const FLinearColor CurSkyC = SkyComp->GetLightColor();
                    SkyComp->SetLightColor(FMath::Lerp(CurSkyC, FLinearColor(0.95f, 0.94f, 0.96f, 1.0f), Profile.SkyColorNeutralize));
                }
                SkyComp->bLowerHemisphereIsBlack = false;
                const FLinearColor CurLow = SkyComp->LowerHemisphereColor;
                SkyComp->SetLowerHemisphereColor(FLinearColor(
                    FMath::Min(FMath::Max(CurLow.R, Profile.MinLowerHemiColor.R), 0.16f),
                    FMath::Min(FMath::Max(CurLow.G, Profile.MinLowerHemiColor.G), 0.16f),
                    FMath::Min(FMath::Max(CurLow.B, Profile.MinLowerHemiColor.B), 0.18f),
                    1.0f));
            }
        }
        else if (ADirectionalLight* Sun = Cast<ADirectionalLight>(Act))
        {
            ActiveSunLight = Sun;
            if (UDirectionalLightComponent* SunComp = Cast<UDirectionalLightComponent>(Sun->GetLightComponent()))
            {
                // 按赛道校准直晒强度与色温（保持阳光明媚高光比）
                SunComp->SetIntensity(FMath::Clamp(SunComp->Intensity * Profile.SunIntensityScale, 1600.0f, 5200.0f));
                if (Profile.SunMinTemperatureK > 1000.0f)
                {
                    SunComp->SetUseTemperature(true);
                    SunComp->SetTemperature(FMath::Max(SunComp->Temperature, Profile.SunMinTemperatureK));
                    const FLinearColor CurC = SunComp->GetLightColor();
                    SunComp->SetLightColor(FMath::Lerp(CurC, FLinearColor(1.0f, 0.86f, 0.72f, 1.0f), 0.45f));
                }
                ApplySunShadowPreset(Sun);
                SunComp->CascadeDistributionExponent = 3.0f;
                SunComp->CascadeTransitionFraction = 0.25f;
                SunComp->ShadowBias = 0.35f;
                SunComp->ShadowSlopeBias = 0.50f;
                SunComp->ContactShadowLength = 0.08f;
                SunComp->ContactShadowLengthInWS = false;
                SunComp->bUseInsetShadowsForMovableObjects = false;
                SunComp->MarkRenderStateDirty();
            }
        }
        else if (ASkyAtmosphere* AtmoAct = Cast<ASkyAtmosphere>(Act))
        {
            if (USkyAtmosphereComponent* AtmoComp = AtmoAct->GetComponent())
            {
                ActiveSkyAtmosphere = AtmoComp;
                if (ActiveMapId == TEXT("coast-club")
                    && AtmoComp->TransformMode == ESkyAtmosphereTransformMode::PlanetTopAtAbsoluteWorldOrigin)
                {
                    // 让大气地表的切线落在远海网格背后，消除海面上沿露出的暗带。
                    AtmoComp->TransformMode = ESkyAtmosphereTransformMode::PlanetTopAtComponentTransform;
                    FVector Location = AtmoComp->GetComponentLocation();
                    Location.Z = -CoastPlanetTopDropKm * 100000.0;
                    AtmoComp->SetWorldLocation(Location);
                    bCoastPlanetTopLowered = true;
                }
                if (Profile.SkyAtmoLumScale < 0.99f)
                {
                    const FLinearColor Lum = AtmoComp->SkyLuminanceFactor;
                    // 压低过浓红橙天光同时微补蓝通道，让高空回归柔和冷灰蓝渐变
                    AtmoComp->SetSkyLuminanceFactor(FLinearColor(
                        Lum.R * Profile.SkyAtmoLumScale * 0.88f,
                        Lum.G * Profile.SkyAtmoLumScale * 0.96f,
                        Lum.B * FMath::Min(1.05f, Profile.SkyAtmoLumScale * 1.18f),
                        1.0f));
                }
                if (Profile.SkyAtmoMieScale < 0.99f)
                {
                    AtmoComp->SetMieScatteringScale(AtmoComp->MieScatteringScale * Profile.SkyAtmoMieScale);
                }
                AtmoComp->MarkRenderStateDirty();
            }
        }
        else if (AExponentialHeightFog* FogAct = Cast<AExponentialHeightFog>(Act))
        {
            if (UExponentialHeightFogComponent* FogComp = FogAct->GetComponent())
            {
                ActiveHeightFog = FogComp;
                // 保持 0–140 m 近中景车辆、标线、护栏与树木清澈锐利，仅在远景柔和融合山海空气感
                FogComp->SetFogDensity(FMath::Clamp(FogComp->FogDensity * Profile.FogDensityScale, 0.003f, 0.048f));
                FogComp->SetFogMaxOpacity(FMath::Clamp(FogComp->FogMaxOpacity + Profile.FogMaxOpacityBoost, 0.18f, 0.56f));
                FogComp->SetStartDistance(FMath::Clamp(FMath::Max(FogComp->StartDistance, Profile.FogMinStartDistCm), Profile.FogMinStartDistCm, 24000.0f));
                FogComp->DirectionalInscatteringStartDistance = FMath::Max(FogComp->DirectionalInscatteringStartDistance, 12000.0f);
                if (Profile.FogDesaturate > 0.01f)
                {
                    const FLinearColor CurFog = FogComp->FogInscatteringLuminance;
                    const float Gray = 0.299f * CurFog.R + 0.587f * CurFog.G + 0.114f * CurFog.B;
                    const FLinearColor SoftNeutral(Gray * 0.88f, Gray * 0.90f, Gray * 1.02f, 1.0f);
                    FogComp->SetFogInscatteringColor(FMath::Lerp(CurFog, SoftNeutral, Profile.FogDesaturate) * 0.82f);
                    const FLinearColor CurDir = FogComp->DirectionalInscatteringLuminance;
                    FogComp->SetDirectionalInscatteringColor(FMath::Lerp(CurDir, FLinearColor(0.92f, 0.74f, 0.54f, 1.0f), Profile.FogDesaturate) * 0.68f);
                }
                FogComp->MarkRenderStateDirty();
            }
        }
        else if (AVolumetricCloud* CloudAct = Cast<AVolumetricCloud>(Act))
        {
            if (UVolumetricCloudComponent* CloudComp = CloudAct->FindComponentByClass<UVolumetricCloudComponent>())
            {
                ActiveVolumetricCloud = CloudComp;
                // 为 Epic Nubis 生产级体积云实例创建动态 MID，按 7 章天时 × 3 世界实时平滑调控云量/密度/雷暴/云色
                if (UMaterialInterface* BaseCloudMat = CloudComp->GetMaterial())
                {
                    ActiveVolumetricCloudMID = UMaterialInstanceDynamic::Create(BaseCloudMat, this);
                    if (ActiveVolumetricCloudMID)
                    {
                        CloudComp->SetMaterial(ActiveVolumetricCloudMID);
                    }
                }
                CloudComp->SetTracingMaxDistance(85.0f);
                const int32 QIdx = FMath::Clamp(QualityPresetIdx, 0, 2);
                CloudComp->SetViewSampleCountScale(QIdx == 0 ? 0.85f : (QIdx == 1 ? 1.00f : 1.25f));
                CloudComp->SetbUsePerSampleAtmosphericLightTransmittance(true);
            }
        }
        else if (APostProcessVolume* Ppv = Cast<APostProcessVolume>(Act))
        {
            // 统一由 ChaseCamera 持有唯一一份 M_PP_FourSeasons，避免 GlobalPostProcess 与相机重复叠加全屏后处理材质
            if (Ppv->Settings.WeightedBlendables.Array.Num() > 0)
            {
                Ppv->Settings.WeightedBlendables.Array.Reset();
            }
        }
        else if (UHierarchicalInstancedStaticMeshComponent* Comp = Act->FindComponentByClass<UHierarchicalInstancedStaticMeshComponent>())
        {
            const UStaticMesh* Mesh = Comp->GetStaticMesh();
            const FString Key = Mesh ? (Mesh->GetName() + TEXT(" ") + Act->GetName()) : Act->GetName();
            const bool bGrassOrFlower = Key.Contains(TEXT("Grass"), ESearchCase::IgnoreCase)
                || Key.Contains(TEXT("Wildflower"), ESearchCase::IgnoreCase)
                || Key.Contains(TEXT("Lavender"), ESearchCase::IgnoreCase)
                || Key.Contains(TEXT("Flower"), ESearchCase::IgnoreCase);
            const bool bShrubOrBush = Key.Contains(TEXT("Shrub"), ESearchCase::IgnoreCase)
                || Key.Contains(TEXT("Bush"), ESearchCase::IgnoreCase);
            const bool bSmallOutcrop = Key.Contains(TEXT("AngularOutcrops"), ESearchCase::IgnoreCase)
                || Key.Contains(TEXT("BoulderAng"), ESearchCase::IgnoreCase);
            const int32 TreeWpoDist = (QualityPresetIdx == 0) ? 4500 : ((QualityPresetIdx == 1) ? 7500 : 11000);

            if (bGrassOrFlower)
            {
                if (bEndlessTilesActive)
                {
                    // 无限高速 5 瓦片并存，75–110 m 亚像素平滑淡出草花（仍高于原图 85 m 基准），削减百万级远距非 Nanite 草三角
                    Comp->SetCullDistances(7500, 11000);
                    Comp->SetCachedMaxDrawDistance(0.0f);
                    Comp->bNeverDistanceCull = false;
                }
                else if (Comp->InstanceEndCullDistance <= 0)
                {
                    Comp->SetCullDistances(0, 0);
                    Comp->SetCachedMaxDrawDistance(0.0f);
                    Comp->bNeverDistanceCull = true;
                }
                Comp->SetWorldPositionOffsetDisableDistance(3800);
                Comp->SetCastShadow(false);
                Comp->bAffectDynamicIndirectLighting = false;
                Comp->bAffectDistanceFieldLighting = false;
                Comp->MarkRenderStateDirty();
            }
            else if (bShrubOrBush || bSmallOutcrop)
            {
                if (bEndlessTilesActive)
                {
                    Comp->SetCullDistances(32000, 46000);
                    Comp->SetCachedMaxDrawDistance(0.0f);
                    Comp->bNeverDistanceCull = false;
                }
                else if (Comp->InstanceEndCullDistance <= 0)
                {
                    Comp->SetCullDistances(0, 0);
                    Comp->SetCachedMaxDrawDistance(0.0f);
                    Comp->bNeverDistanceCull = true;
                }
                Comp->SetWorldPositionOffsetDisableDistance(5500);
                Comp->SetCastShadow(false);
                Comp->bAffectDynamicIndirectLighting = false;
                Comp->bAffectDistanceFieldLighting = false;
                Comp->MarkRenderStateDirty();
            }
            else
            {
                if (Comp->InstanceEndCullDistance <= 0)
                {
                    Comp->SetCullDistances(0, 0);
                    Comp->SetCachedMaxDrawDistance(0.0f);
                    Comp->bNeverDistanceCull = true;
                }
                const int32 ExistingWpo = Comp->WorldPositionOffsetDisableDistance;
                const int32 TargetWpo = (ExistingWpo > 0) ? FMath::Min(ExistingWpo, TreeWpoDist) : TreeWpoDist;
                Comp->SetWorldPositionOffsetDisableDistance(TargetWpo);
                Comp->bAffectDistanceFieldLighting = false;
                Comp->MarkRenderStateDirty();
            }
        }
        else if (AStaticMeshActor* StaticAct = Cast<AStaticMeshActor>(Act))
        {
            if (UStaticMeshComponent* MeshComp = StaticAct->GetStaticMeshComponent())
            {
                const UStaticMesh* Mesh = MeshComp->GetStaticMesh();
                const FString Key = Mesh ? (Mesh->GetName() + TEXT(" ") + Act->GetName()) : Act->GetName();
                if (MeshComp->LDMaxDrawDistance <= 0.0f)
                {
                    MeshComp->SetCachedMaxDrawDistance(0.0f);
                    MeshComp->bNeverDistanceCull = true;
                }
                if (Key.Contains(TEXT("Striping"), ESearchCase::IgnoreCase)
                    || Key.Contains(TEXT("Ocean"), ESearchCase::IgnoreCase)
                    || Key.Contains(TEXT("Water"), ESearchCase::IgnoreCase)
                    || Key.Contains(TEXT("Stream"), ESearchCase::IgnoreCase)
                    || Key.Contains(TEXT("CloudSea"), ESearchCase::IgnoreCase)
                    || Key.Contains(TEXT("SkyDome"), ESearchCase::IgnoreCase))
                {
                    MeshComp->SetCastShadow(false);
                }
            }
        }
    }
    if (bCoastPlanetTopLowered)
    {
        CloudPlanetOffsetKm = CoastPlanetTopDropKm;
        // 云层海拔以大气地表为基准，补回下移量以保留云层的世界高度。
        for (TActorIterator<AVolumetricCloud> It(World); It; ++It)
        {
            if (UVolumetricCloudComponent* Cloud = It->FindComponentByClass<UVolumetricCloudComponent>())
            {
                Cloud->SetLayerBottomAltitude(Cloud->LayerBottomAltitude + CoastPlanetTopDropKm);
            }
        }
    }
    for (const auto& Sky : CalibratedSkyLights)
    {
        if (USkyLightComponent* SkyComp = Sky.Key.Get())
        {
            if (!SkyComp->bRealTimeCapture)
            {
                SkyComp->RecaptureSky();
            }
        }
    }
}

void ACareerBridgeGameMode::ApplyMapAtmosphereProfile()
{
    if (!AtmosphereMPC)
    {
        AtmosphereMPC = LoadObject<UMaterialParameterCollection>(
            nullptr, TEXT("/Game/CoastSprint/Materials/MPC_CoastalAtmosphere.MPC_CoastalAtmosphere"));
    }
    if (!AtmospherePostProcessMat)
    {
        AtmospherePostProcessMat = LoadObject<UMaterialInterface>(
            nullptr, AtmosphereMaterialPath);
    }

    const FMapAtmosphereProfile Profile = GetMapAtmosphereProfile(ActiveMapId);
    ActiveRoadWetness = Profile.RoadWetness;
    ActiveSunGlowBase = Profile.SunGlowBase;
    ActiveSunGlowColor = Profile.SunGlowColor;
    ActivePuddleSkyTint = Profile.PuddleSkyTint;

    if (ChaseCamera)
    {
        if (UCameraComponent* Camera = ChaseCamera->GetCameraComponent())
        {
            Camera->PostProcessBlendWeight = 1.0f;
            FPostProcessSettings& PP = Camera->PostProcessSettings;

            // 0) 按赛道精准校准手动曝光（避免黄昏/红叶图套用正午 +1.75 EV 导致高亮刺眼发爆）
            PP.bOverride_AutoExposureBias = true;
            PP.AutoExposureBias = Profile.ExposureBias;

            // 1) 清透高反差 ACES Filmic 色调曲线（恢复扎实黑位锚点与清亮高光肩部，彻底告别旧白膜）
            PP.bOverride_FilmSlope = true;
            PP.FilmSlope = 0.90f;
            PP.bOverride_FilmToe = true;
            PP.FilmToe = 0.46f;
            PP.bOverride_FilmShoulder = true;
            PP.FilmShoulder = 0.26f;

            PP.bOverride_ColorSaturation = true;
            PP.ColorSaturation = Profile.Saturation;
            PP.bOverride_ColorContrast = true;
            PP.ColorContrast = Profile.Contrast;
            PP.bOverride_ColorGamma = true;
            PP.ColorGamma = Profile.Gamma;
            PP.bOverride_ColorGain = true;
            PP.ColorGain = Profile.Gain;
            PP.bOverride_ColorOffset = true;
            PP.ColorOffset = Profile.Offset;

            // 2) 柔和太阳/水洼高光泛光 + 连续光学微暗角
            PP.bOverride_BloomMethod = true;
            PP.BloomMethod = BM_SOG;
            PP.bOverride_BloomIntensity = true;
            PP.BloomIntensity = Profile.BloomIntensity;
            PP.bOverride_BloomThreshold = true;
            PP.BloomThreshold = Profile.BloomThreshold;
            PP.bOverride_VignetteIntensity = true;
            PP.VignetteIntensity = Profile.VignetteIntensity;

            PP.bOverride_AmbientOcclusionIntensity = true;
            PP.AmbientOcclusionIntensity = 0.68f;
            PP.bOverride_AmbientOcclusionRadius = true;
            PP.AmbientOcclusionRadius = 115.0f;

            AtmosphereBlendableIndex = INDEX_NONE;
            UMaterialInterface* ChosenPpMat = (IsDynamicWeatherActive() && FourSeasonsPostProcessMat)
                ? FourSeasonsPostProcessMat.Get()
                : AtmospherePostProcessMat.Get();
            if (ChosenPpMat)
            {
                TArray<FWeightedBlendable>& Blendables = PP.WeightedBlendables.Array;
                AtmosphereBlendableIndex = Blendables.IndexOfByPredicate([ChosenPpMat](const FWeightedBlendable& Blendable)
                {
                    return Blendable.Object == ChosenPpMat;
                });
                if (AtmosphereBlendableIndex == INDEX_NONE)
                {
                    AtmosphereBlendableIndex = Blendables.Add(FWeightedBlendable(1.0f, ChosenPpMat));
                }
                Blendables[AtmosphereBlendableIndex].Weight = 1.0f;
            }
        }
    }
    ApplyReflectionPostProcess();

    if (UWorld* World = GetWorld(); World && AtmosphereMPC)
    {
        AtmosphereMPCInstance = World->GetParameterCollectionInstance(AtmosphereMPC);
        bAtmosphereParametersWritten = false;
        if (AtmosphereMPCInstance)
        {
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("RoadWetness"), ActiveRoadWetness);
            AtmosphereMPCInstance->SetVectorParameterValue(TEXT("SunGlowColor"), ActiveSunGlowColor);
            AtmosphereMPCInstance->SetVectorParameterValue(TEXT("PuddleSkyTint"), ActivePuddleSkyTint);
        }
    }
}

void ACareerBridgeGameMode::UpdateAtmosphereRuntimeFx(float DeltaSeconds, bool bBrakingNow)
{
    UCameraComponent* Camera = ChaseCamera ? ChaseCamera->GetCameraComponent() : nullptr;
    if (!Camera)
    {
        return;
    }

    const float Dt = FMath::Clamp(DeltaSeconds, 0.0005f, 0.05f);
    const bool bDrivingActive = (RacePhaseCode == 2);
    // 155 km/h 以下保持 100% 原生清晰零模糊，仅在 155–265 km/h 极速冲刺时极轻介入最外围边角；彻底禁用色散避免画面发虚
    const float TargetSpeedNorm = (bDrivingActive && CameraModeIdx != 3)
        ? float(FMath::Clamp((CarSpeedKph - 155.0) / 110.0, 0.0, 1.0))
        : 0.0f;
    const float SpeedAlpha = 1.0f - FMath::Exp(-7.0f * Dt);
    SmoothedSpeedNorm = FMath::Lerp(SmoothedSpeedNorm, TargetSpeedNorm, SpeedAlpha);

    const float TargetBrake = (bDrivingActive && bBrakingNow) ? 1.0f : 0.0f;
    const float BrakeAlpha = 1.0f - FMath::Exp(-12.0f * Dt);
    SmoothedBrakeGlow = FMath::Lerp(SmoothedBrakeGlow, TargetBrake, BrakeAlpha);

    const float SpeedCurve = FMath::Pow(FMath::Clamp(SmoothedSpeedNorm, 0.0f, 1.0f), 1.6f);
    const float RadialBlurVal = TargetSpeedNorm > 0.0f ? FMath::Clamp(SpeedCurve * 0.45f, 0.0f, 0.45f) : 0.0f;
    const float CaShiftVal = 0.0f;

    // 投影真实太阳方向到视口 UV，驱动中远景前向大气太阳光晕
    float Aspect = 16.0f / 9.0f;
    if (GEngine && GEngine->GameViewport)
    {
        FVector2D VpSize;
        GEngine->GameViewport->GetViewportSize(VpSize);
        if (VpSize.X > 10.0 && VpSize.Y > 10.0)
        {
            Aspect = float(VpSize.X / VpSize.Y);
        }
    }
    float SunU = 0.5f;
    float SunV = 0.22f;
    float SunVis = 0.0f;
    if (ActiveSunLight)
    {
        const FRotator CamR = ChaseCamera->GetActorRotation();
        const FVector CamFwd = CamR.Vector();
        const FVector CamRight = FRotationMatrix(CamR).GetUnitAxis(EAxis::Y);
        const FVector CamUp = FRotationMatrix(CamR).GetUnitAxis(EAxis::Z);
        const FVector ToSun = -ActiveSunLight->GetActorForwardVector().GetSafeNormal();
        const float DotFwd = float(FVector::DotProduct(ToSun, CamFwd));
        if (DotFwd > 0.15f)
        {
            const float TanHalfX = FMath::Tan(FMath::DegreesToRadians(Camera->FieldOfView * 0.5f));
            const float TanHalfY = TanHalfX / FMath::Max(Aspect, 0.5f);
            const float NdcX = float(FVector::DotProduct(ToSun, CamRight)) / FMath::Max(DotFwd * TanHalfX, 1e-4f);
            const float NdcY = float(FVector::DotProduct(ToSun, CamUp)) / FMath::Max(DotFwd * TanHalfY, 1e-4f);
            SunU = 0.5f + 0.5f * NdcX;
            SunV = 0.5f - 0.5f * NdcY;
            SunVis = FMath::SmoothStep(0.28f, 0.88f, DotFwd);
        }
    }
    const float SunGlowStrength = ActiveSunGlowBase * SunVis * (bDrivingActive ? 1.0f : 0.65f);
    TArray<FWeightedBlendable>& Blendables = Camera->PostProcessSettings.WeightedBlendables.Array;
    if (Blendables.IsValidIndex(AtmosphereBlendableIndex))
    {
        Blendables[AtmosphereBlendableIndex].Weight = 1.0f;
    }
    if (!AtmosphereMPCInstance)
    {
        return;
    }

    // 车辆世界位置与前后/左右单位向量（供水洼着色器渲染车底接触阴影与车尾红灯倒影）
    const FVector CarFwd = FRotator(0.0, CarRot.Yaw, 0.0).Vector().GetSafeNormal2D();
    const FVector CarRgt = FVector(-CarFwd.Y, CarFwd.X, 0.0).GetSafeNormal2D();

    static const FName ScalarNames[] = {
        TEXT("IsDriving"), TEXT("SpeedNorm"), TEXT("BrakeGlow"), TEXT("RadialBlurStrength"),
        TEXT("CAShiftStrength"), TEXT("SunVis"), TEXT("SunGlowStrength"),
    };
    const float Scalars[] = { bDrivingActive ? 1.0f : 0.0f, SmoothedSpeedNorm, SmoothedBrakeGlow,
        RadialBlurVal, CaShiftVal, SunVis, SunGlowStrength };
    for (int32 i = 0; i < UE_ARRAY_COUNT(Scalars); ++i)
    {
        if (!bAtmosphereParametersWritten || !FMath::IsNearlyEqual(LastAtmosphereScalars[i], Scalars[i], 0.00001f))
        {
            AtmosphereMPCInstance->SetScalarParameterValue(ScalarNames[i], Scalars[i]);
            LastAtmosphereScalars[i] = Scalars[i];
        }
    }

    static const FName VectorNames[] = {
        TEXT("PlayerWorldPos"), TEXT("PlayerForward"), TEXT("PlayerRight"), TEXT("SunScreenUV")
    };
    const FLinearColor Vectors[] = {
        FLinearColor(float(CarPosCm.X), float(CarPosCm.Y), float(CarPosCm.Z), 1.0f),
        FLinearColor(float(CarFwd.X), float(CarFwd.Y), 0.0f, 0.0f),
        FLinearColor(float(CarRgt.X), float(CarRgt.Y), BrakeLampHalfWidthCm, 0.0f),
        FLinearColor(SunU, SunV, Aspect, 0.0f),
    };
    for (int32 i = 0; i < UE_ARRAY_COUNT(Vectors); ++i)
    {
        if (!bAtmosphereParametersWritten || !LastAtmosphereVectors[i].Equals(Vectors[i], 0.00001f))
        {
            AtmosphereMPCInstance->SetVectorParameterValue(VectorNames[i], Vectors[i]);
            LastAtmosphereVectors[i] = Vectors[i];
        }
    }
    bAtmosphereParametersWritten = true;
    UpdateDynamicWeatherVisuals(Dt);
}

void ACareerBridgeGameMode::UpdateSmoothedCarPose(float DeltaSeconds)
{
    if (!bCarPoseInitialized)
    {
        return;
    }
    const bool bPoseDesync = (PoseRing.Num() >= 2) && (FVector::DistSquared(PoseRing.Last().PosCm, SimTargetPosCm) > 90000.0);
    if (bForceSnapPose || bPoseDesync || RacePhaseCode != 2 || PoseRing.Num() < 2)
    {
        if (bPoseDesync)
        {
            PoseRing.Reset();
        }
        CarPosCm = SimTargetPosCm;
        CarRenderQuat = SimTargetQuat;
        CarRot = CarRenderQuat.Rotator();
        SmoothedCamYawDeg = CarRot.Yaw;
        if (LatestSimTime >= 0.0)
        {
            RenderSimTime = FMath::Max(0.0, LatestSimTime - PoseBufferDelaySec);
        }
        if (RacePhaseCode == 2 && (bForceSnapPose || bPoseDesync))
        {
            bCamInitialized = false;
            bPendingCameraCutThisFrame = true;
        }
        bForceSnapPose = false;
        return;
    }

    const double Dt = FMath::Clamp(double(DeltaSeconds), 0.0005, 0.05);
    const FSimPoseSample& Newest = PoseRing.Last();
    const double TargetRenderTime = Newest.SimTime - PoseBufferDelaySec;
    if (RenderSimTime < 0.0)
    {
        RenderSimTime = TargetRenderTime;
    }
    else
    {
        const double ClockErr = TargetRenderTime - (RenderSimTime + Dt);
        const double Rate = FMath::Clamp(1.0 + 5.0 * ClockErr, 0.88, 1.12);
        RenderSimTime = FMath::Min(RenderSimTime + Dt * Rate, Newest.SimTime + PoseExtrapolationSec);
    }

    const double EvalTime = FMath::Max(RenderSimTime, PoseRing[0].SimTime);
    if (EvalTime > Newest.SimTime)
    {
        const double ExtraSec = FMath::Min(EvalTime - Newest.SimTime, PoseExtrapolationSec);
        // 积分线性衰减的速度，预测窗口末端平滑停住。
        const double TravelSec = ExtraSec * (1.0 - 0.5 * ExtraSec / PoseExtrapolationSec);
        CarPosCm = Newest.PosCm + Newest.VelCm * TravelSec;
        CarRenderQuat = Newest.Quat;
        CarRot = CarRenderQuat.Rotator();
        return;
    }

    int32 Hi = PoseRing.Num() - 1;
    while (Hi > 1 && PoseRing[Hi - 1].SimTime > EvalTime)
    {
        --Hi;
    }
    const FSimPoseSample& A = PoseRing[Hi - 1];
    const FSimPoseSample& B = PoseRing[Hi];
    const double SegDt = FMath::Max(1e-5, B.SimTime - A.SimTime);
    const double T = FMath::Clamp((EvalTime - A.SimTime) / SegDt, 0.0, 1.0);
    const double T2 = T * T;
    const double T3 = T2 * T;
    const double H00 = 2.0 * T3 - 3.0 * T2 + 1.0;
    const double H10 = T3 - 2.0 * T2 + T;
    const double H01 = -2.0 * T3 + 3.0 * T2;
    const double H11 = T3 - T2;

    const FVector Displacement = B.PosCm - A.PosCm;
    const FVector TangentA = LimitPoseTangent(A.VelCm * SegDt, Displacement);
    const FVector TangentB = LimitPoseTangent(B.VelCm * SegDt, Displacement);
    CarPosCm = A.PosCm * H00 + TangentA * H10 + B.PosCm * H01 + TangentB * H11;
    CarRenderQuat = FQuat::Slerp(A.Quat, B.Quat, float(T)).GetNormalized();
    CarRot = CarRenderQuat.Rotator();
}

void ACareerBridgeGameMode::LoadVehicleManifest()
{
    VehicleCatalog.Reset();
    FString Path = FPaths::ProjectContentDir() / TEXT("Data/vehicles_manifest.json");
    if (!FPaths::FileExists(Path))
    {
        Path = FPaths::ProjectDir() / TEXT("Import/Vehicles/vehicles_manifest.json");
    }
    FString JsonText;
    if (!FFileHelper::LoadFileToString(JsonText, *Path))
    {
        UE_LOG(LogTemp, Warning, TEXT("Vehicle manifest not found: %s"), *Path);
        return;
    }

    TSharedPtr<FJsonObject> Root;
    const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(JsonText);
    if (!FJsonSerializer::Deserialize(Reader, Root) || !Root.IsValid())
    {
        UE_LOG(LogTemp, Warning, TEXT("Failed to parse vehicle manifest: %s"), *Path);
        return;
    }

    const TArray<TSharedPtr<FJsonValue>>* Arr = nullptr;
    if (!Root->TryGetArrayField(TEXT("vehicles"), Arr) || !Arr)
    {
        return;
    }

    for (const TSharedPtr<FJsonValue>& Val : *Arr)
    {
        const TSharedPtr<FJsonObject> Obj = Val.IsValid() ? Val->AsObject() : nullptr;
        if (!Obj.IsValid()) continue;

        FVehicleVisualAsset Entry;
        Obj->TryGetStringField(TEXT("design_id"), Entry.DesignId);
        Obj->TryGetStringField(TEXT("asset_name"), Entry.AssetName);
        Obj->TryGetStringField(TEXT("body_mesh"), Entry.BodyMeshPath);
        Obj->TryGetNumberField(TEXT("wheel_radius_m"), Entry.WheelRadiusM);

        const TArray<TSharedPtr<FJsonValue>>* WheelsArr = nullptr;
        if (Obj->TryGetArrayField(TEXT("wheel_meshes"), WheelsArr) && WheelsArr && WheelsArr->Num() >= 4)
        {
            for (int32 i = 0; i < 4; ++i)
            {
                if ((*WheelsArr)[i].IsValid())
                {
                    Entry.WheelMeshPaths[i] = (*WheelsArr)[i]->AsString();
                }
            }
        }

        const TArray<TSharedPtr<FJsonValue>>* HubsArr = nullptr;
        if (Obj->TryGetArrayField(TEXT("wheel_hubs_cm"), HubsArr) && HubsArr && HubsArr->Num() >= 4)
        {
            for (int32 i = 0; i < 4; ++i)
            {
                const TArray<TSharedPtr<FJsonValue>>* VecArr = nullptr;
                if ((*HubsArr)[i].IsValid() && (*HubsArr)[i]->TryGetArray(VecArr) && VecArr && VecArr->Num() >= 3)
                {
                    Entry.WheelHubsCm[i] = FVector(
                        (*VecArr)[0]->AsNumber(),
                        (*VecArr)[1]->AsNumber(),
                        (*VecArr)[2]->AsNumber());
                }
            }
        }

        if (!Entry.DesignId.IsEmpty() && !Entry.BodyMeshPath.IsEmpty())
        {
            VehicleCatalog.Add(Entry.DesignId, Entry);
        }
    }
    UE_LOG(LogTemp, Log, TEXT("Loaded %d vehicle visual assets from manifest."), VehicleCatalog.Num());
}

void ACareerBridgeGameMode::LoadVehicleLampLayout()
{
    const FString Path = FPaths::ProjectContentDir() / TEXT("Data/vehicle_lamps.json");
    FString Text;
    TSharedPtr<FJsonObject> Root;
    if (!FFileHelper::LoadFileToString(Text, *Path)
        || !FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Text), Root) || !Root.IsValid())
    {
        UE_LOG(LogTemp, Error, TEXT("Vehicle lamp layout unavailable: %s"), *Path);
        return;
    }

    static const TCHAR* PatchNames[] = {
        TEXT("tail_left"), TEXT("tail_right"), TEXT("signal_left"), TEXT("signal_right"),
        TEXT("head_left"), TEXT("head_right"), TEXT("center_brake"), TEXT("reverse_left"), TEXT("reverse_right")
    };
    static_assert(UE_ARRAY_COUNT(PatchNames) == LampCount);
    for (TPair<FString, FVehicleVisualAsset>& Entry : VehicleCatalog)
    {
        const TSharedPtr<FJsonObject>* Layout = nullptr;
        if (!Root->TryGetObjectField(Entry.Key, Layout) || !Layout || !Layout->IsValid())
        {
            UE_LOG(LogTemp, Warning, TEXT("Vehicle lamp layout missing: %s"), *Entry.Key);
            continue;
        }
        for (int32 i = 0; i < LampCount; ++i)
        {
            const TArray<TSharedPtr<FJsonValue>>* Values = nullptr;
            if (!(*Layout)->TryGetArrayField(PatchNames[i], Values) || Values->Num() != 8)
            {
                continue;
            }
            const auto& V = *Values;
            FVehicleLampPatch& Lamp = Entry.Value.Lamps[i];
            Lamp.BoundsFraction = FVector(V[0]->AsNumber(), V[1]->AsNumber(), V[2]->AsNumber());
            Lamp.Normal = FVector(V[3]->AsNumber(), V[4]->AsNumber(), V[5]->AsNumber()).GetSafeNormal();
            Lamp.SizeCm = FVector2D(V[6]->AsNumber(), V[7]->AsNumber());
        }
    }
}

void ACareerBridgeGameMode::PrepareLampMaterials()
{
    LampPlane = LoadCachedMesh(TEXT("/Engine/BasicShapes/Plane.Plane"));
    UMaterialInterface* PatchMat = LoadObject<UMaterialInterface>(nullptr,
        LampMaterialPath);
    UMaterialInterface* LensMat = LoadObject<UMaterialInterface>(nullptr,
        LensMaterialPath);
    if (!LampPlane || !PatchMat || !LensMat)
    {
        UE_LOG(LogTemp, Error, TEXT("Vehicle lamp mesh or materials are missing"));
        return;
    }

    const FLinearColor Red(1.0f, 0.018f, 0.008f);
    const FLinearColor Amber(1.0f, 0.31f, 0.023f);
    const FLinearColor Ice(0.70f, 0.85f, 1.0f);
    const FLinearColor Colors[] = { Red, Red, Amber, Ice, FLinearColor::White, Red, Red, Amber };
    const float Gains[] = { 0.24f, 1.60f, 1.24f, 1.30f, 0.95f, 0.13f, 0.64f, 0.014f };
    for (int32 i = 0; i < UE_ARRAY_COUNT(Colors); ++i)
    {
        UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(i < LensDim ? PatchMat : LensMat, this);
        Mid->SetVectorParameterValue(TEXT("LampColor"), Colors[i]);
        Mid->SetScalarParameterValue(TEXT("LampGain"), Gains[i]);
        if (i == LensAmber)
        {
            Mid->SetVectorParameterValue(TEXT("LensTint"), FLinearColor(0.42f, 0.13f, 0.018f));
        }
        LampMaterials.Add(Mid);
    }

    // NPC 独立自动前大灯与尾灯示宽材质（避免被玩家手动开关车灯连带调暗）
    NpcHeadLampMat = UMaterialInstanceDynamic::Create(PatchMat, this);
    NpcHeadLampMat->SetVectorParameterValue(TEXT("LampColor"), FLinearColor(0.92f, 0.96f, 1.00f));
    NpcHeadLampMat->SetScalarParameterValue(TEXT("LampGain"), 0.85f);
    NpcTailLampMat = UMaterialInstanceDynamic::Create(PatchMat, this);
    NpcTailLampMat->SetVectorParameterValue(TEXT("LampColor"), Red);
    NpcTailLampMat->SetScalarParameterValue(TEXT("LampGain"), 0.24f);
    AppliedNpcHeadGain = -1.0f;
    AppliedNpcTailGain = -1.0f;
}

void ACareerBridgeGameMode::FitVehicleLamps(UStaticMeshComponent* Body, FVehicleLampRig& Rig,
    const FVehicleVisualAsset& Spec, bool bPlayer)
{
    if (!Body->GetStaticMesh() || LampMaterials.IsEmpty())
    {
        return;
    }

    AActor* VehicleActor = Body->GetOwner();
    const FBox Bounds = Body->GetStaticMesh()->GetBoundingBox();
    const FBox PlaneBounds = LampPlane->GetBoundingBox();
    for (int32 i = 0; i < (bPlayer ? LampCount : LampCenterBrake); ++i)
    {
        const FVehicleLampPatch& Lamp = Spec.Lamps[i];
        const bool bValidPatch = Lamp.SizeCm.X > 0.0 && Lamp.SizeCm.Y > 0.0 && !Lamp.Normal.IsNearlyZero();
        UStaticMeshComponent*& Patch = Rig.Patches[i];
        if (!bValidPatch)
        {
            if (Patch)
            {
                Patch->SetStaticMesh(nullptr);
                Patch->SetVisibility(false, false);
            }
            continue;
        }
        if (!Patch)
        {
            Patch = NewObject<UStaticMeshComponent>(VehicleActor);
            Patch->SetMobility(EComponentMobility::Movable);
            Patch->SetCollisionEnabled(ECollisionEnabled::NoCollision);
            Patch->SetGenerateOverlapEvents(false);
            Patch->SetCastShadow(false);
            Patch->SetupAttachment(Body);
            Patch->SetVisibility(false, false);
            Patch->RegisterComponent();
        }
        Patch->SetStaticMesh(LampPlane);
        Patch->SetRelativeLocation(Bounds.Min + Bounds.GetSize() * Lamp.BoundsFraction);
        Patch->SetRelativeRotation(FRotationMatrix::MakeFromZX(Lamp.Normal, FVector::YAxisVector).Rotator());
        Patch->SetRelativeScale3D(FVector(Lamp.SizeCm.X / PlaneBounds.GetSize().X,
            Lamp.SizeCm.Y / PlaneBounds.GetSize().Y, 1.0));
        const auto Material = i <= LampTailRight ? TailDim : i <= LampSignalRight ? AmberSignal
            : i <= LampHeadRight ? CoolHead : i == LampCenterBrake ? TailBright : ReverseWhite;
        if (!bPlayer && i >= LampHeadLeft && i <= LampHeadRight && NpcHeadLampMat)
        {
            Patch->SetMaterial(0, NpcHeadLampMat);
        }
        else if (!bPlayer && i <= LampTailRight && NpcTailLampMat)
        {
            Patch->SetMaterial(0, NpcTailLampMat);
        }
        else
        {
            Patch->SetMaterial(0, LampMaterials[Material]);
        }
    }

    // 只接管独立灯罩，保留同时承载车漆、内饰或其他细节的贴图材质。
    Rig.TailLensSlots.Reset();
    const TArray<UMaterialInterface*> Materials = Body->GetMaterials();
    for (int32 Idx = 0; Idx < Materials.Num(); ++Idx)
    {
        if (!Materials[Idx])
        {
            continue;
        }
        const FString Name = Materials[Idx]->GetName();
        if (Name == TEXT("M_CarTaillight_Glow") || Name == TEXT("M_Veh_Tail"))
        {
            Rig.TailLensSlots.Add(Idx);
        }
        else if (Name == TEXT("M_CarAmber_Glow") || Name == TEXT("M_Veh_Amber"))
        {
            Body->SetMaterial(Idx, LampMaterials[LensAmber]);
        }
    }
    Rig.AppliedState = MAX_uint8;
    ApplyLampState(Body, Rig, bPlayer ? 0 : LampsVisible);

    if (!bPlayer)
    {
        return;
    }
    if (!BrakeRoadLight)
    {
        BrakeRoadLight = NewObject<UPointLightComponent>(VehicleActor, TEXT("BrakeRoadLight"));
        BrakeRoadLight->SetupAttachment(Body);
        BrakeRoadLight->SetMobility(EComponentMobility::Movable);
        BrakeRoadLight->SetCastShadows(false);
        BrakeRoadLight->SetSpecularScale(0.0f);
        BrakeRoadLight->SetIntensityUnits(ELightUnits::Candelas);
        BrakeRoadLight->SetIntensity(190.0f);
        BrakeRoadLight->SetLightColor(FLinearColor(1.0f, 0.027f, 0.015f));
        BrakeRoadLight->SetAttenuationRadius(260.0f);
        BrakeRoadLight->SetVolumetricScatteringIntensity(0.0f);
        BrakeRoadLight->SetVisibility(false);
        BrakeRoadLight->RegisterComponent();

        auto MakeHeadSpot = [&](const TCHAR* Name, float IntensityCd, float InnerDeg, float OuterDeg, float RadiusCm, float PitchDeg) -> USpotLightComponent*
        {
            USpotLightComponent* Spot = NewObject<USpotLightComponent>(VehicleActor, Name);
            Spot->SetupAttachment(Body);
            Spot->SetMobility(EComponentMobility::Movable);
            Spot->SetCastShadows(false);
            Spot->SetAffectTranslucentLighting(false);
            Spot->SetIntensityUnits(ELightUnits::Candelas);
            Spot->SetIntensity(IntensityCd);
            Spot->SetLightColor(FLinearColor(1.0f, 0.96f, 0.88f));
            Spot->SetInnerConeAngle(InnerDeg);
            Spot->SetOuterConeAngle(OuterDeg);
            Spot->SetAttenuationRadius(RadiusCm);
            Spot->SetVolumetricScatteringIntensity(0.0f);
            Spot->SetRelativeRotation(FRotator(PitchDeg, 0.0, 0.0));
            Spot->SetVisibility(false);
            Spot->RegisterComponent();
            return Spot;
        };

        // 左右双远近主大灯 + 中置近景广角铺路补光（按 -4 EV 曝光标定，零投影开销，雷暴可清晰照亮 70–95 m 湿滑路面）
        HeadRoadLight = MakeHeadSpot(TEXT("HeadRoadLightLeft"), 240000.0f, 11.0f, 30.0f, 8500.0f, -2.8f);
        HeadRoadLightRight = MakeHeadSpot(TEXT("HeadRoadLightRight"), 240000.0f, 11.0f, 30.0f, 8500.0f, -2.8f);
        HeadRoadFillLight = MakeHeadSpot(TEXT("HeadRoadFillLight"), 24000.0f, 26.0f, 54.0f, 2800.0f, -9.0f);
        bAppliedHeadlightVisible = false;
        bAppliedHeadlightStorm = false;
        AppliedHeadlightGain = -1.0f;
    }
    BrakeLampHalfWidthCm = 66.0f;
    if (Rig.Patches[LampTailLeft] && Rig.Patches[LampTailRight])
    {
        const double Left = Rig.Patches[LampTailLeft]->GetRelativeLocation().Y;
        const double Right = Rig.Patches[LampTailRight]->GetRelativeLocation().Y;
        BrakeLampHalfWidthCm = float(FMath::Abs(Right - Left) * 0.5);
    }
    const double HeadHalfY = FMath::Clamp(Bounds.GetExtent().Y * 0.68, 48.0, 78.0);
    const double HeadZ = FMath::Clamp(Bounds.Min.Z + Bounds.GetSize().Z * 0.48, 52.0, 74.0);
    BrakeRoadLight->SetRelativeLocation(FVector(Bounds.Min.X - 68.0, Bounds.GetCenter().Y, 28.0));
    HeadRoadLight->SetRelativeLocation(FVector(Bounds.Max.X + 6.0, Bounds.GetCenter().Y - HeadHalfY, HeadZ));
    if (HeadRoadLightRight)
    {
        HeadRoadLightRight->SetRelativeLocation(FVector(Bounds.Max.X + 6.0, Bounds.GetCenter().Y + HeadHalfY, HeadZ));
    }
    if (HeadRoadFillLight)
    {
        HeadRoadFillLight->SetRelativeLocation(FVector(Bounds.Max.X + 10.0, Bounds.GetCenter().Y, HeadZ - 6.0));
    }
}

void ACareerBridgeGameMode::ApplyLampState(UStaticMeshComponent* Body, FVehicleLampRig& Rig, uint8 State)
{
    if (Rig.AppliedState == State || LampMaterials.IsEmpty())
    {
        return;
    }
    const bool bBraking = (State & LampsBrake) != 0;
    if ((Rig.AppliedState ^ State) & LampsBrake)
    {
        for (int32 Idx : Rig.TailLensSlots)
        {
            Body->SetMaterial(Idx, LampMaterials[bBraking ? LensBright : LensDim]);
        }
    }
    const bool bShow = (State & LampsVisible) != 0;
    const bool bShowPatch[] = {
        bShow, bShow, bShow && (State & LampsLeft), bShow && (State & LampsRight),
        bShow, bShow, bShow && bBraking, bShow && (State & LampsReverse), bShow && (State & LampsReverse)
    };
    for (int32 i = 0; i < LampCount; ++i)
    {
        if (UStaticMeshComponent* Patch = Rig.Patches[i]; Patch && Patch->GetStaticMesh())
        {
            Patch->SetVisibility(bShowPatch[i], false);
            if (i <= LampTailRight && ((Rig.AppliedState ^ State) & LampsBrake))
            {
                const bool bIsNpcTail = (Body->GetOwner() != PlayerCar && NpcTailLampMat != nullptr);
                Patch->SetMaterial(0, bBraking ? LampMaterials[TailBright] : (bIsNpcTail ? NpcTailLampMat : LampMaterials[TailDim]));
            }
        }
    }
    Rig.AppliedState = State;
}

void ACareerBridgeGameMode::CycleHeadlightMode()
{
    HeadlightMode = (HeadlightMode + 1) % 3;
    UpdatePlayerLamps(SimBrake > 0.08f);
    SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
    HudToastText = FString::Printf(TEXT("车灯 · %s"), *GetHeadlightStatusLabel());
    HudToastExpireTime = Elapsed + 2.2;
}

FString ACareerBridgeGameMode::GetHeadlightStatusLabel() const
{
    if (HeadlightMode == 1)
    {
        return TEXT("常亮");
    }
    if (HeadlightMode == 2)
    {
        return TEXT("关闭");
    }
    return bHeadlightsLit ? TEXT("自动 · 已亮") : TEXT("自动 · 待命");
}

FString ACareerBridgeGameMode::GetHeadlightShortLabel() const
{
    if (HeadlightMode == 1)
    {
        return TEXT("常亮");
    }
    if (HeadlightMode == 2)
    {
        return TEXT("关");
    }
    return bHeadlightsLit ? TEXT("自动") : TEXT("待命");
}

float ACareerBridgeGameMode::GetWeatherSwitchPulse() const
{
    const double Age = Elapsed - WeatherSwitchPulseTime;
    if (Age < 0.0 || Age > 0.72)
    {
        return 0.0f;
    }
    const float T = float(Age / 0.72);
    // 快速点亮后平滑柔和回落，呈现灵动岛呼吸微光
    const float Rise = FMath::Clamp(T / 0.16f, 0.0f, 1.0f);
    const float Fall = FMath::Pow(1.0f - T, 1.85f);
    return FMath::Clamp(Rise * Fall, 0.0f, 1.0f);
}

void ACareerBridgeGameMode::UpdatePlayerLamps(bool bBraking)
{
    if (!PlayerCar || !BrakeRoadLight)
    {
        return;
    }
    const bool bInRun = RacePhaseCode != 0 || ShotStation >= 0.0;
    const bool bPlayerInTunnel = (ActiveMapId == TEXT("metro-interchange") && CarPosCm.Z < -380.0);
    const bool bStormCond = bPlayerInTunnel || (WeatherState.bActive
        && (WeatherState.StormIntensity > 0.22f || WeatherState.RainIntensity > 0.20f || WeatherState.NightFactor > 0.35f));
    const bool bAutoNeedBeam = bStormCond
        || ActiveMapId == TEXT("expressway-amber") || ActiveMapId == TEXT("coast-final")
        || ActiveMapId == TEXT("ridge-club") || ActiveMapId == TEXT("budget-valley")
        || (WeatherState.bActive && (WeatherState.SunPitch > -16.0f || WeatherState.SnowCoverage > 0.45f));
    const bool bWantHeadlights = bInRun && (HeadlightMode == 1 || (HeadlightMode == 0 && bAutoNeedBeam));
    bHeadlightsLit = bWantHeadlights;

    const uint8 State = (bInRun && !bCockpitVisible ? LampsVisible : 0)
        | (bInRun && bBraking ? LampsBrake : 0)
        | (bInRun && CarGear < 0 ? LampsReverse : 0);
    ApplyLampState(PlayerCar->GetStaticMeshComponent(), PlayerLamps, State);
    BrakeRoadLight->SetVisibility(bInRun && bBraking);

    if (HeadRoadLight)
    {
        const bool bStormBeam = bStormCond || HeadlightMode == 1;
        if (bAppliedHeadlightVisible != bWantHeadlights || bAppliedHeadlightStorm != bStormBeam || AppliedHeadlightGain < 0.0f)
        {
            bAppliedHeadlightVisible = bWantHeadlights;
            bAppliedHeadlightStorm = bStormBeam;

            const float MainCd = bStormCond ? 820000.0f : (HeadlightMode == 1 ? 480000.0f : 280000.0f);
            const float MainRadius = bStormCond ? 11800.0f : (HeadlightMode == 1 ? 9800.0f : 8600.0f);
            const float FillCd = bStormCond ? 52000.0f : (HeadlightMode == 1 ? 32000.0f : 22000.0f);
            const float FillRadius = bStormCond ? 3600.0f : 2800.0f;
            const FLinearColor BeamCol = bStormCond
                ? FLinearColor(0.94f, 0.98f, 1.00f)
                : FLinearColor(1.00f, 0.96f, 0.88f);

            auto ApplySpot = [&](USpotLightComponent* Spot, float Cd, float Rad)
            {
                if (!Spot) return;
                Spot->SetVisibility(bWantHeadlights);
                if (bWantHeadlights)
                {
                    Spot->SetIntensity(Cd);
                    Spot->SetAttenuationRadius(Rad);
                    Spot->SetLightColor(BeamCol);
                }
            };
            ApplySpot(HeadRoadLight, MainCd, MainRadius);
            ApplySpot(HeadRoadLightRight, MainCd, MainRadius);
            ApplySpot(HeadRoadFillLight, FillCd, FillRadius);

            const float TargetHeadGain = bWantHeadlights ? (bStormBeam ? 3.4f : 2.1f) : 1.30f;
            if (LampMaterials.IsValidIndex(CoolHead) && LampMaterials[CoolHead]
                && !FMath::IsNearlyEqual(AppliedHeadlightGain, TargetHeadGain, 0.05f))
            {
                LampMaterials[CoolHead]->SetScalarParameterValue(TEXT("LampGain"), TargetHeadGain);
                AppliedHeadlightGain = TargetHeadGain;
            }
        }
    }
}

void ACareerBridgeGameMode::EnsureWheelComponents()
{
    if (!PlayerCar || !PlayerCar->GetRootComponent())
    {
        return;
    }
    static const TCHAR* WheelNames[4] = {
        TEXT("DynamicWheelFL"),
        TEXT("DynamicWheelFR"),
        TEXT("DynamicWheelRL"),
        TEXT("DynamicWheelRR"),
    };
    for (int32 i = 0; i < 4; ++i)
    {
        if (WheelComps[i])
        {
            continue;
        }
        UStaticMeshComponent* Comp = NewObject<UStaticMeshComponent>(PlayerCar, WheelNames[i]);
        Comp->SetMobility(EComponentMobility::Movable);
        Comp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
        Comp->SetCastShadow(true);
        Comp->AttachToComponent(PlayerCar->GetRootComponent(), FAttachmentTransformRules::KeepRelativeTransform);
        Comp->RegisterComponent();
        WheelComps[i] = Comp;
    }
}

void ACareerBridgeGameMode::EnsureCockpitComponents()
{
    if (!PlayerCar || !PlayerCar->GetRootComponent() || CockpitShellComp)
    {
        return;
    }

    if (!CockpitShellMesh)
    {
        CockpitShellMesh = LoadCachedMesh(CockpitShellPath);
    }
    if (!CockpitSteeringWheelMesh)
    {
        CockpitSteeringWheelMesh = LoadCachedMesh(CockpitWheelPath);
    }
    if (!CockpitNeedleMesh)
    {
        CockpitNeedleMesh = LoadCachedMesh(CockpitNeedlePath);
    }

    auto MakeCockpitMeshComp = [&](const TCHAR* Name, USceneComponent* Parent, UStaticMesh* Mesh, const FVector& Loc, const FRotator& Rot) -> UStaticMeshComponent*
    {
        UStaticMeshComponent* Comp = NewObject<UStaticMeshComponent>(PlayerCar, Name);
        Comp->SetMobility(EComponentMobility::Movable);
        Comp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
        Comp->SetCastShadow(false);
        if (Mesh)
        {
            Comp->SetStaticMesh(Mesh);
        }
        Comp->AttachToComponent(Parent, FAttachmentTransformRules::KeepRelativeTransform);
        Comp->SetRelativeLocation(Loc);
        Comp->SetRelativeRotation(Rot);
        Comp->SetVisibility(false, false);
        Comp->RegisterComponent();
        return Comp;
    };

    // 统一驾驶舱根节点，随当前车型坐姿高度整体上下偏移，保证壳体、方向盘、指针、换挡灯与补光灯零错位联动
    CockpitRoot = NewObject<USceneComponent>(PlayerCar, TEXT("CockpitRoot"));
    CockpitRoot->SetMobility(EComponentMobility::Movable);
    CockpitRoot->AttachToComponent(PlayerCar->GetRootComponent(), FAttachmentTransformRules::KeepRelativeTransform);
    CockpitRoot->SetRelativeLocation(FVector::ZeroVector);
    CockpitRoot->SetRelativeRotation(FRotator::ZeroRotator);
    CockpitRoot->RegisterComponent();

    auto MakeAnchor = [&](const TCHAR* Name, const FVector& Loc, const FRotator& Rot) -> USceneComponent*
    {
        USceneComponent* Anchor = NewObject<USceneComponent>(PlayerCar, Name);
        Anchor->SetMobility(EComponentMobility::Movable);
        Anchor->AttachToComponent(CockpitRoot, FAttachmentTransformRules::KeepRelativeTransform);
        Anchor->SetRelativeLocation(Loc);
        Anchor->SetRelativeRotation(Rot);
        Anchor->RegisterComponent();
        return Anchor;
    };

    // 1) 座舱主体（挂载在 CockpitRoot 下，随车型坐姿高度同步偏移）
    CockpitShellComp = MakeCockpitMeshComp(
        TEXT("CockpitShell"),
        CockpitRoot,
        CockpitShellMesh,
        FVector::ZeroVector,
        FRotator::ZeroRotator);

    // 2) 独立 D 型运动方向盘（转向柱倾角 Pitch=-18° 使盘面微仰朝向驾驶员眼点，运行时仅绕 Roll 旋转）
    CockpitWheelAnchor = MakeAnchor(TEXT("CockpitWheelAnchor"), FVector(25.0, -34.0, 81.5), FRotator(-18.0, 0.0, 0.0));
    CockpitWheelComp = MakeCockpitMeshComp(
        TEXT("CockpitSteeringWheel"),
        CockpitWheelAnchor,
        CockpitSteeringWheelMesh,
        FVector::ZeroVector,
        FRotator::ZeroRotator);

    // 3) 左表(车速)与右表(转速) 3D 发光红指针（精确对齐 gauge_plane_point: Center=(49.5,-34,96.5), Pitch=-14°, u=±7.85, depth=+0.38）
    const double GaugePitchRad = FMath::DegreesToRadians(14.0);
    const FVector GaugeNormal(-FMath::Cos(GaugePitchRad), 0.0, FMath::Sin(GaugePitchRad));
    const FVector GaugeCenter(49.5, -34.0, 96.5);
    const FVector SpeedOrigin = GaugeCenter + FVector(0.0, -7.85, 0.0) + GaugeNormal * 0.38;
    const FVector RpmOrigin = GaugeCenter + FVector(0.0, +7.85, 0.0) + GaugeNormal * 0.38;

    CockpitSpeedAnchor = MakeAnchor(TEXT("CockpitSpeedAnchor"), SpeedOrigin, FRotator(-14.0, 0.0, 0.0));
    CockpitSpeedNeedleComp = MakeCockpitMeshComp(
        TEXT("CockpitSpeedNeedle"),
        CockpitSpeedAnchor,
        CockpitNeedleMesh,
        FVector::ZeroVector,
        FRotator(0.0, 0.0, -135.0));

    CockpitRpmAnchor = MakeAnchor(TEXT("CockpitRpmAnchor"), RpmOrigin, FRotator(-14.0, 0.0, 0.0));
    CockpitRpmNeedleComp = MakeCockpitMeshComp(
        TEXT("CockpitRpmNeedle"),
        CockpitRpmAnchor,
        CockpitNeedleMesh,
        FVector::ZeroVector,
        FRotator(0.0, 0.0, -135.0));

    // 4) 极柔和座舱室内环境微补光（确保强烈逆光落日下方向盘金属、碳纤与缝线皮革依然层次清晰）
    CockpitFillLight = NewObject<UPointLightComponent>(PlayerCar, TEXT("CockpitFillLight"));
    CockpitFillLight->SetMobility(EComponentMobility::Movable);
    CockpitFillLight->SetCastShadows(false);
    CockpitFillLight->SetIntensityUnits(ELightUnits::Candelas);
    CockpitFillLight->SetIntensity(26.0f);
    CockpitFillLight->SetAttenuationRadius(175.0f);
    CockpitFillLight->SetLightColor(FLinearColor(0.96f, 0.95f, 0.98f, 1.0f));
    CockpitFillLight->SetUseInverseSquaredFalloff(false);
    CockpitFillLight->SetLightFalloffExponent(2.0f);
    CockpitFillLight->AttachToComponent(CockpitRoot, FAttachmentTransformRules::KeepRelativeTransform);
    CockpitFillLight->SetRelativeLocation(FVector(12.0, -18.0, 124.0));
    CockpitFillLight->SetVisibility(false, false);
    CockpitFillLight->RegisterComponent();

    if (LampPlane && !LampMaterials.IsEmpty())
    {
        // 复用仪表平面坐标。网格本地 +Z 为正面，本地 Y 沿仪表的竖向。
        constexpr double ShiftLightU[CockpitShiftLightCount] = { -4.8, -2.4, 0.0, 2.4, 4.8 };
        const FVector GaugeUp(FMath::Sin(GaugePitchRad), 0.0, FMath::Cos(GaugePitchRad));
        const FVector ShiftLightCenter = GaugeCenter + GaugeUp * 6.95 + GaugeNormal * 0.55;
        const FRotator ShiftLightRotation = FRotationMatrix::MakeFromZY(GaugeNormal, GaugeUp).Rotator();
        const FVector PlaneSize = LampPlane->GetBoundingBox().GetSize();
        const FVector ShiftLightScale(1.7 / PlaneSize.X, 0.42 / PlaneSize.Y, 1.0);
        UMaterial* ShiftLightMaterial = LampMaterials[LensDim]->GetMaterial();
        for (int32 i = 0; i < CockpitShiftLightCount; ++i)
        {
            const FString Name = FString::Printf(TEXT("CockpitShiftLight%d"), i + 1);
            UStaticMeshComponent* Comp = MakeCockpitMeshComp(*Name, CockpitRoot, LampPlane,
                ShiftLightCenter + FVector(0.0, ShiftLightU[i], 0.0), ShiftLightRotation);
            Comp->SetRelativeScale3D(ShiftLightScale);
            Comp->SetGenerateOverlapEvents(false);
            CockpitShiftLightComps[i] = Comp;

            UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(ShiftLightMaterial, Comp);
            CockpitShiftLightMIDs[i] = Mid;
            CockpitShiftLightColors[i] = FLinearColor::Black;
            Mid->SetVectorParameterValue(TEXT("LensTint"), FLinearColor(0.009f, 0.010f, 0.011f));
            Mid->SetScalarParameterValue(TEXT("LampGain"), 1.0f);
            Mid->SetVectorParameterValue(TEXT("LampColor"), CockpitShiftLightColors[i]);
            Comp->SetMaterial(0, Mid);
        }
    }

    bCockpitVisible = false;
    ApplyActiveCockpitProfile();
}

void ACareerBridgeGameMode::ApplyActiveCockpitProfile()
{
    if (!CockpitRoot)
    {
        return;
    }
    const FString& EffectiveId = !LoadedCarId.IsEmpty()
        ? LoadedCarId
        : (!ForcedShotCarId.IsEmpty() ? ForcedShotCarId : ActiveCarId);
    const FCockpitViewProfile& Profile = ResolveCockpitViewProfile(EffectiveId);
    CockpitRoot->SetRelativeLocation(FVector(0.0, 0.0, Profile.CockpitOffsetZCm));
}

void ACareerBridgeGameMode::SetCockpitVisibility(bool bShowCockpit)
{
    if (!PlayerCar)
    {
        return;
    }
    if (UStaticMeshComponent* BodyComp = PlayerCar->GetStaticMeshComponent())
    {
        // 只切换外部车壳自身显隐（bPropagateToChildren=false），不影响子节点驾驶舱
        BodyComp->SetVisibility(!bShowCockpit, false);
    }
    for (int32 i = 0; i < 4; ++i)
    {
        if (WheelComps[i])
        {
            WheelComps[i]->SetVisibility(!bShowCockpit, false);
        }
    }
    if (CockpitShellComp) CockpitShellComp->SetVisibility(bShowCockpit, false);
    if (CockpitWheelComp) CockpitWheelComp->SetVisibility(bShowCockpit, false);
    if (CockpitSpeedNeedleComp) CockpitSpeedNeedleComp->SetVisibility(bShowCockpit, false);
    if (CockpitRpmNeedleComp) CockpitRpmNeedleComp->SetVisibility(bShowCockpit, false);
    if (CockpitFillLight) CockpitFillLight->SetVisibility(bShowCockpit, false);
    for (UStaticMeshComponent* Comp : CockpitShiftLightComps)
    {
        if (Comp)
        {
            Comp->SetVisibility(bShowCockpit, false);
        }
    }
    bCockpitVisible = bShowCockpit;
}

void ACareerBridgeGameMode::UpdateCockpitVisuals(float DeltaSeconds)
{
    const bool bInDrivingView = (RacePhaseCode == 1 || RacePhaseCode == 2 || ShotStation >= 0.0);
    const bool bWantCockpit = (CameraModeIdx == 3) && bInDrivingView && !(ShotStation >= 0.0 && FParse::Param(FCommandLine::Get(), TEXT("FrontView")));
    if (bWantCockpit != bCockpitVisible)
    {
        SetCockpitVisibility(bWantCockpit);
    }
    if (!bWantCockpit)
    {
        return;
    }

    const double Dt = FMath::Clamp(double(DeltaSeconds), 0.0005, 0.05);
    const double NeedleAlpha = 1.0 - FMath::Exp(-14.0 * Dt);
    SmoothedNeedleSpeedKph = FMath::Lerp(SmoothedNeedleSpeedKph, FMath::Abs(CarSpeedKph), NeedleAlpha);
    SmoothedNeedleRpm = FMath::Lerp(SmoothedNeedleRpm, FMath::Clamp(CarRpm, 700.0, 8200.0), NeedleAlpha);

    // 方向盘按真实前轮转向角 14.5:1 转向比丝滑旋转（SmoothedSteerDeg > 0 为右转 -> Roll 顺时针正旋）
    if (CockpitWheelComp)
    {
        const double WheelRollDeg = FMath::Clamp(SmoothedSteerDeg * 14.5, -420.0, 420.0);
        CockpitWheelComp->SetRelativeRotation(FRotator(0.0, 0.0, WheelRollDeg));
    }

    // 左表车速指针：0..240 km/h 映射到 -135°..+135°
    if (CockpitSpeedNeedleComp)
    {
        const double SpdFrac = FMath::Clamp(SmoothedNeedleSpeedKph / 240.0, 0.0, 1.02);
        CockpitSpeedNeedleComp->SetRelativeRotation(FRotator(0.0, 0.0, -135.0 + SpdFrac * 270.0));
    }

    // 右表转速指针：0..8000 RPM 映射到 -135°..+135°
    if (CockpitRpmNeedleComp)
    {
        const double RpmFrac = FMath::Clamp(SmoothedNeedleRpm / 8000.0, 0.0, 1.02);
        CockpitRpmNeedleComp->SetRelativeRotation(FRotator(0.0, 0.0, -135.0 + RpmFrac * 270.0));
    }

    constexpr double ShiftRpm[CockpitShiftLightCount] = { 5200.0, 5800.0, 6300.0, 6750.0, 7150.0 };
    static const FLinearColor Green(0.025f, 1.10f, 0.095f);
    static const FLinearColor Amber(1.45f, 0.43f, 0.018f);
    static const FLinearColor Red(2.15f, 0.024f, 0.012f);
    static const FLinearColor ShiftColors[CockpitShiftLightCount] = { Green, Green, Amber, Amber, Red };
    static const FLinearColor FlashRed(2.80f, 0.030f, 0.015f);
    const bool bAtShiftLimit = CarRpm >= 7450.0;
    const bool bFlashOn = bAtShiftLimit && FMath::Fmod(GetWorld()->GetTimeSeconds(), 0.125) < 0.0625;
    for (int32 i = 0; i < CockpitShiftLightCount; ++i)
    {
        const FLinearColor& Color = bAtShiftLimit ? (bFlashOn ? FlashRed : FLinearColor::Black)
            : (CarRpm >= ShiftRpm[i] ? ShiftColors[i] : FLinearColor::Black);
        if (UMaterialInstanceDynamic* Mid = CockpitShiftLightMIDs[i]; Mid && Color != CockpitShiftLightColors[i])
        {
            Mid->SetVectorParameterValue(TEXT("LampColor"), Color);
            CockpitShiftLightColors[i] = Color;
        }
    }
}

UStaticMesh* ACareerBridgeGameMode::LoadCachedMesh(const FString& AssetPath)
{
    if (AssetPath.IsEmpty())
    {
        return nullptr;
    }
    if (TObjectPtr<UStaticMesh>* Found = LoadedMeshCache.Find(AssetPath); Found && Found->Get())
    {
        return Found->Get();
    }
    UStaticMesh* Mesh = LoadObject<UStaticMesh>(nullptr, *AssetPath);
    if (Mesh)
    {
        LoadedMeshCache.Add(AssetPath, Mesh);
    }
    else
    {
        UE_LOG(LogTemp, Warning, TEXT("Failed to load vehicle mesh: %s"), *AssetPath);
    }
    return Mesh;
}

void ACareerBridgeGameMode::ApplyActiveVehicleMesh(const FString& DesignId)
{
    if (!PlayerCar)
    {
        return;
    }
    const FString TargetId = !ForcedShotCarId.IsEmpty() ? ForcedShotCarId : DesignId;
    const FVehicleVisualAsset* Spec = VehicleCatalog.Find(TargetId);
    if (!Spec)
    {
        Spec = VehicleCatalog.Find(TEXT("gr86-2022-premium-6mt"));
    }
    if (!Spec)
    {
        SetupCarPaintMaterial();
        return;
    }
    if (LoadedCarId == Spec->DesignId && WheelComps[0] != nullptr)
    {
        ApplyActiveCockpitProfile();
        return;
    }

    EnsureWheelComponents();
    UStaticMeshComponent* BodyComp = PlayerCar->GetStaticMeshComponent();
    if (BodyComp)
    {
        BodyComp->EmptyOverrideMaterials();
        if (UStaticMesh* BodyMesh = LoadCachedMesh(Spec->BodyMeshPath))
        {
            BodyComp->SetStaticMesh(BodyMesh);
            FitVehicleLamps(BodyComp, PlayerLamps, *Spec, true);
        }
    }

    for (int32 i = 0; i < 4; ++i)
    {
        if (!WheelComps[i])
        {
            continue;
        }
        WheelComps[i]->EmptyOverrideMaterials();
        if (UStaticMesh* WMesh = LoadCachedMesh(Spec->WheelMeshPaths[i]))
        {
            WheelComps[i]->SetStaticMesh(WMesh);
            WheelComps[i]->SetRelativeLocation(Spec->WheelHubsCm[i]);
            WheelComps[i]->SetRelativeRotation(FRotator::ZeroRotator);
            WheelComps[i]->SetVisibility(true);
        }
    }

    ActiveWheelRadiusM = FMath::Max(0.15, Spec->WheelRadiusM);
    LoadedCarId = Spec->DesignId;
    ApplyActiveCockpitProfile();
    SetupCarPaintMaterial();
    bPaintDirty = true;
    if (bCockpitVisible)
    {
        SetCockpitVisibility(true);
        bCamInitialized = false;
    }
    UE_LOG(LogTemp, Log, TEXT("Switched active vehicle mesh -> %s (%s)"), *Spec->DesignId, *Spec->AssetName);
}

void ACareerBridgeGameMode::SetupCarPaintMaterial()
{
    CarPaintMIDs.Reset();
    if (!PlayerCar)
    {
        return;
    }
    auto CollectPaintSlots = [this](UStaticMeshComponent* Comp)
    {
        if (!Comp)
        {
            return;
        }
        const TArray<FName> SlotNames = Comp->GetMaterialSlotNames();
        for (int32 i = 0; i < SlotNames.Num(); ++i)
        {
            const FString Low = SlotNames[i].ToString().ToLower().Replace(TEXT(" "), TEXT("")).Replace(TEXT("_"), TEXT(""));
            if (Low.Contains(TEXT("bodypaint")) || Low.Contains(TEXT("carpaint")) || Low == TEXT("paint"))
            {
                if (UMaterialInstanceDynamic* Mid = Comp->CreateAndSetMaterialInstanceDynamic(i))
                {
                    Mid->SetVectorParameterValue(TEXT("PaintColor"), CurrentPaintColor);
                    CarPaintMIDs.Add(Mid);
                }
            }
        }
    };
    CollectPaintSlots(PlayerCar->GetStaticMeshComponent());
    CollectPaintSlots(CockpitShellComp);
    for (int32 i = 0; i < 4; ++i)
    {
        CollectPaintSlots(WheelComps[i]);
    }
}

void ACareerBridgeGameMode::UpdateWheelVisuals(float DeltaSeconds)
{
    if (!WheelComps[0])
    {
        return;
    }
    const double Dt = FMath::Clamp(double(DeltaSeconds), 0.0005, 0.05);
    if (RacePhaseCode == 2 && ShotStation < 0.0)
    {
        const double OmegaDegPerSec = (SignedSpeedMps / FMath::Max(0.15, ActiveWheelRadiusM)) * (180.0 / PI);
        WheelSpinDeg = FMath::Fmod(WheelSpinDeg + OmegaDegPerSec * Dt, 360.0);
        const double SteerAlpha = 1.0 - FMath::Exp(-14.0 * Dt);
        SmoothedSteerDeg = FMath::Lerp(SmoothedSteerDeg, FrontSteerDegTarget, SteerAlpha);
    }
    else
    {
        if (RacePhaseCode == 0 && FMath::Abs(SmoothedSteerDeg) < 0.005)
        {
            return;
        }
        const double ReturnAlpha = 1.0 - FMath::Exp(-8.0 * Dt);
        SmoothedSteerDeg = FMath::Lerp(SmoothedSteerDeg, 0.0, ReturnAlpha);
    }

    const FQuat SpinQuat = FRotator(-WheelSpinDeg, 0.0, 0.0).Quaternion();
    const FQuat FrontQuat = (FRotator(0.0, SmoothedSteerDeg, 0.0).Quaternion() * SpinQuat).GetNormalized();
    for (int32 i = 0; i < 4; ++i)
    {
        if (WheelComps[i])
        {
            WheelComps[i]->SetRelativeRotation(i < 2 ? FrontQuat : SpinQuat);
        }
    }
}

void ACareerBridgeGameMode::ApplyWindowTitle()
{
    if (bWindowTitleSet || !GEngine || !GEngine->GameViewport)
    {
        return;
    }
    TSharedPtr<SWindow> Win = GEngine->GameViewport->GetWindow();
    if (Win.IsValid())
    {
        Win->SetTitle(FText::FromString(TEXT("CoastalDrive")));
        bWindowTitleSet = true;
    }
}

void ACareerBridgeGameMode::MountAtelierHud()
{
    if (!GEngine || !GEngine->GameViewport)
    {
        return;
    }
    if (ShotStation < 0.0 || bShowHudInShot)
    {
        AtelierHudWidget = CreateCoastalAtelierHud(this);
        GEngine->GameViewport->AddViewportWidgetContent(AtelierHudWidget.ToSharedRef(), 100);
    }
    if (ShotStation < 0.0 && !bLiveGameHost)
    {
        AtelierScreensWidget = CreateCoastalAtelierScreens(this);
        GEngine->GameViewport->AddViewportWidgetContent(AtelierScreensWidget.ToSharedRef(), 120);
    }
}

void ACareerBridgeGameMode::UnmountAtelierHud()
{
    if (GEngine && GEngine->GameViewport)
    {
        if (AtelierScreensWidget.IsValid())
        {
            GEngine->GameViewport->RemoveViewportWidgetContent(AtelierScreensWidget.ToSharedRef());
        }
        if (AtelierHudWidget.IsValid())
        {
            GEngine->GameViewport->RemoveViewportWidgetContent(AtelierHudWidget.ToSharedRef());
        }
    }
    AtelierScreensWidget.Reset();
    AtelierHudWidget.Reset();
}

void ACareerBridgeGameMode::UpdateInputMode()
{
    if (ShotStation >= 0.0 || bLiveGameHost)
    {
        return;
    }
    const bool bWantMouse = (RacePhaseCode == 0 || RacePhaseCode == 3 || RacePhaseCode == 4);
    if (bWantMouse == bMenuMouseActive)
    {
        return;
    }
    if (APlayerController* PC = GetWorld()->GetFirstPlayerController())
    {
        bMenuMouseActive = bWantMouse;
        PC->bShowMouseCursor = bWantMouse;
        if (bWantMouse)
        {
            FInputModeGameAndUI Mode;
            Mode.SetLockMouseToViewportBehavior(EMouseLockMode::DoNotLock);
            Mode.SetHideCursorDuringCapture(false);
            PC->SetInputMode(Mode);
        }
        else
        {
            FInputModeGameOnly Mode;
            PC->SetInputMode(Mode);
            if (FSlateApplication::IsInitialized())
            {
                FSlateApplication::Get().SetAllUserFocusToGameViewport();
            }
        }
    }
}

void ACareerBridgeGameMode::HandleMenuKeyboard(APlayerController* PC)
{
    if (!PC || bLiveGameHost)
    {
        return;
    }
    const bool bUp = PC->WasInputKeyJustPressed(EKeys::Up) || PC->WasInputKeyJustPressed(EKeys::W);
    const bool bDown = PC->WasInputKeyJustPressed(EKeys::Down) || PC->WasInputKeyJustPressed(EKeys::S);
    const bool bLeft = PC->WasInputKeyJustPressed(EKeys::Left) || PC->WasInputKeyJustPressed(EKeys::A);
    const bool bRight = PC->WasInputKeyJustPressed(EKeys::Right) || PC->WasInputKeyJustPressed(EKeys::D);
    const bool bEnter = PC->WasInputKeyJustPressed(EKeys::Enter) || PC->WasInputKeyJustPressed(EKeys::SpaceBar);

    if (RacePhaseCode == 0)
    {
        if (CurrentScreen == EAtelierScreen::Home)
        {
            if (bUp) { HomeSelectedCard = WrapIndex(HomeSelectedCard, -1, 3); SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}")); }
            else if (bDown) { HomeSelectedCard = WrapIndex(HomeSelectedCard, 1, 3); SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}")); }
            else if (bEnter) { ActivateHomeCard(HomeSelectedCard); }
        }
        else if (CurrentScreen == EAtelierScreen::CareerBoard)
        {
            if (bLeft || bRight)
            {
                BoardChapter = WrapIndex(BoardChapter, bRight ? 1 : -1, 3);
                for (const FSimEventItem& Ev : CareerEvents)
                {
                    if (Ev.Chapter == BoardChapter)
                    {
                        SelectedEventId = Ev.Id;
                        break;
                    }
                }
                SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                ++StateRevision;
            }
            else if (bUp || bDown)
            {
                TArray<FString> ChapterIds;
                for (const FSimEventItem& Ev : CareerEvents)
                {
                    if (Ev.Chapter == BoardChapter) ChapterIds.Add(Ev.Id);
                }
                if (ChapterIds.Num() > 0)
                {
                    int32 Cur = ChapterIds.IndexOfByKey(SelectedEventId);
                    if (Cur == INDEX_NONE) Cur = 0;
                    SelectedEventId = ChapterIds[WrapIndex(Cur, bDown ? 1 : -1, ChapterIds.Num())];
                    SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                    ++StateRevision;
                }
            }
            else if (bEnter)
            {
                NavigateTo(EAtelierScreen::CareerBrief);
            }
        }
        else if (CurrentScreen == EAtelierScreen::CareerBrief)
        {
            if (bEnter)
            {
                const FSimEventItem* Ev = FindEventById(SelectedEventId);
                if (Ev && Ev->bPlayable)
                {
                    StartCareerEvent(Ev->Id);
                }
            }
        }
        else if (CurrentScreen == EAtelierScreen::MapSelect)
        {
            const int32 MapCount = MapCatalog.Num();
            if (MapCount > 0)
            {
                int32 CurIdx = 0;
                for (int32 i = 0; i < MapCount; ++i)
                {
                    if (MapCatalog[i].Id == SelectedMapId)
                    {
                        CurIdx = i;
                        break;
                    }
                }
                int32 Delta = 0;
                if (bLeft) Delta = -1;
                else if (bRight) Delta = 1;
                else if (bUp) Delta = -2;
                else if (bDown) Delta = 2;
                if (Delta != 0)
                {
                    SelectedMapId = MapCatalog[WrapIndex(CurIdx, Delta, MapCount)].Id;
                    SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                    ++StateRevision;
                }
                else if (bEnter)
                {
                    StartFreeDriveOnMap(SelectedMapId);
                }
            }
        }
        else if (CurrentScreen == EAtelierScreen::EndlessHighway)
        {
            if (bUp || bDown)
            {
                static const TCHAR* EndlessIds[3] = {
                    TEXT("four-seasons"),
                    TEXT("expressway-morning"),
                    TEXT("expressway-amber"),
                };
                int32 CurIdx = 0;
                for (int32 i = 0; i < 3; ++i)
                {
                    if (SelectedEndlessMapId == EndlessIds[i])
                    {
                        CurIdx = i;
                        break;
                    }
                }
                CurIdx = WrapIndex(CurIdx, bDown ? 1 : -1, 3);
                SelectedEndlessMapId = EndlessIds[CurIdx];
                SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                ++StateRevision;
            }
            else if (bLeft || bRight)
            {
                static const TCHAR* Densities[3] = { TEXT("light"), TEXT("normal"), TEXT("busy") };
                int32 CurIdx = (TrafficDensity == TEXT("light")) ? 0 : (TrafficDensity == TEXT("busy") ? 2 : 1);
                CurIdx = WrapIndex(CurIdx, bRight ? 1 : -1, 3);
                SetTrafficDensityPreference(Densities[CurIdx]);
            }
            else if (PC->WasInputKeyJustPressed(EKeys::Tab) || PC->WasInputKeyJustPressed(EKeys::C))
            {
                bEndlessChallenge = !bEndlessChallenge;
                SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                ++StateRevision;
            }
            else if (bEnter)
            {
                StartEndlessHighway(SelectedEndlessMapId, TrafficDensity, bEndlessChallenge);
            }
        }
        else if (CurrentScreen == EAtelierScreen::Garage)
        {
            if (PC->WasInputKeyJustPressed(EKeys::Q))
            {
                GarageSubTab = WrapIndex(GarageSubTab, -1, 4);
                SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                ++StateRevision;
            }
            else if (PC->WasInputKeyJustPressed(EKeys::E))
            {
                GarageSubTab = WrapIndex(GarageSubTab, 1, 4);
                SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                ++StateRevision;
            }
            else if (PC->WasInputKeyJustPressed(EKeys::R))
            {
                ResetGarageCamera();
            }
        }
        else if (CurrentScreen == EAtelierScreen::Settings)
        {
            if (PC->WasInputKeyJustPressed(EKeys::Q) || PC->WasInputKeyJustPressed(EKeys::E))
            {
                const int32 Delta = PC->WasInputKeyJustPressed(EKeys::E) ? 1 : -1;
                SettingsCategory = WrapIndex(SettingsCategory, Delta, 4);
                ResetSettingsDetailForCategory();
                SendJsonCommand(FString::Printf(TEXT("{\"op\":\"set_music_preview\",\"enabled\":%s}"),
                    SettingsCategory == 1 ? TEXT("true") : TEXT("false")));
                SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                ++StateRevision;
            }
        }
    }
    else if (RacePhaseCode == 3 && bSettingsFromPause && CurrentScreen == EAtelierScreen::Settings)
    {
        if (PC->WasInputKeyJustPressed(EKeys::Q) || PC->WasInputKeyJustPressed(EKeys::E))
        {
            const int32 Delta = PC->WasInputKeyJustPressed(EKeys::E) ? 1 : -1;
            SettingsCategory = WrapIndex(SettingsCategory, Delta, 4);
            ResetSettingsDetailForCategory();
            SendJsonCommand(FString::Printf(TEXT("{\"op\":\"set_music_preview\",\"enabled\":%s}"),
                SettingsCategory == 1 ? TEXT("true") : TEXT("false")));
            SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
            ++StateRevision;
        }
    }
    else if (RacePhaseCode == 3 && !bSettingsFromPause)
    {
        if (bEnter)
        {
            SendSimpleCommand(TEXT("resume"));
        }
    }
    else if (RacePhaseCode == 4)
    {
        if (bEnter)
        {
            if (bAiTrainingTrial || bAiDemoRecording)
            {
                CurrentScreen = EAtelierScreen::AiTraining;
            }
            else if (RunMode == TEXT("distance_challenge") || RunMode == TEXT("endless"))
            {
                CurrentScreen = EAtelierScreen::EndlessHighway;
            }
            else if (RunMode == TEXT("time_trial") || RunMode == TEXT("free_drive"))
            {
                CurrentScreen = EAtelierScreen::MapSelect;
            }
            else
            {
                SyncBoardChapterToSelectedEvent();
                CurrentScreen = EAtelierScreen::CareerBoard;
            }
            SendSimpleCommand(TEXT("menu"));
        }
    }
}

FText ACareerBridgeGameMode::GetShaderPrewarmStageText() const
{
    switch (ShaderPrewarmStage)
    {
    case EShaderPrewarmStage::FileCache: return NSLOCTEXT("CoastalPrewarm", "Pipelines", "预处理渲染管线");
    case EShaderPrewarmStage::Assets: return NSLOCTEXT("CoastalPrewarm", "Assets", "载入车辆与材质");
    case EShaderPrewarmStage::Async: return NSLOCTEXT("CoastalPrewarm", "Async", "收尾整理");
    }
    return FText::GetEmpty();
}

void ACareerBridgeGameMode::BeginShaderPrewarm()
{
    if (!FApp::CanEverRender() || !GDynamicRHI || IsRunningDedicatedServer())
    {
        if (bPrewarmOnly || bRecordPsoTour)
        {
            LogShaderStartup(TEXT("SHADER_PREWARM_UNAVAILABLE reason=no_rendering_rhi"));
            FPlatformMisc::RequestExitWithStatus(false, 1);
            return;
        }
        CompleteStartup();
        return;
    }
    if (bSessionShadersWarmed || bSessionShaderPrewarmAttempted)
    {
        CompleteStartup();
        return;
    }

    ShaderPrewarmStartSec = FPlatformTime::Seconds();
    IFileManager& Files = IFileManager::Get();
    const FString ContentDir = FPaths::ProjectContentDir();
    FString ProjectVersion;
    GConfig->GetString(TEXT("/Script/EngineSettings.GeneralProjectSettings"), TEXT("ProjectVersion"), ProjectVersion, GGameIni);
    ShaderBuildStamp = FString::Printf(TEXT("%s|%s|%s %s|%lld|%lld"), *FEngineVersion::Current().ToString(),
        *ProjectVersion, TEXT(__DATE__), TEXT(__TIME__),
        Files.GetTimeStamp(*(ContentDir / ShaderPrewarmManifest)).GetTicks(),
        Files.GetTimeStamp(*(ContentDir / TEXT("Data/vehicles_manifest.json"))).GetTicks());
    TArray<FString> CookedContainers;
    const FString PakDir = ContentDir / TEXT("Paks");
    Files.FindFiles(CookedContainers, *(PakDir / TEXT("*.utoc")), true, false);
    CookedContainers.Sort();
    for (const FString& Container : CookedContainers)
    {
        const FString Path = PakDir / Container;
        ShaderBuildStamp.Appendf(TEXT("|%s:%lld:%lld"), *Container, Files.FileSize(*Path),
            Files.GetTimeStamp(*Path).GetTicks());
    }

    ShaderGpuAdapter = FString::Printf(TEXT("%s (%04x:%04x, %s)"), *GRHIAdapterName,
        GRHIVendorId, GRHIDeviceId, GDynamicRHI->GetName());
    ShaderDriverVersion = GRHIAdapterInternalDriverVersion.IsEmpty()
        ? GRHIAdapterUserDriverVersion : GRHIAdapterInternalDriverVersion;

    int32 Schema = 0;
    int32 Assets = 0;
    uint32 Bundled = 0;
    FString Build, Adapter, Driver;
    const TSharedPtr<FJsonObject> State = ReadShaderJson(ShaderCacheStatePath());
    bShaderCacheValid = State.IsValid() && HasPersistedShaderPipeline()
        && State->TryGetNumberField(TEXT("schema_version"), Schema) && Schema == ShaderCacheSchemaVersion
        && State->TryGetStringField(TEXT("build_stamp"), Build) && Build == ShaderBuildStamp
        && State->TryGetStringField(TEXT("gpu_adapter"), Adapter) && Adapter == ShaderGpuAdapter
        && State->TryGetStringField(TEXT("driver_version"), Driver) && Driver == ShaderDriverVersion
        && State->TryGetNumberField(TEXT("bundled_compiled"), Bundled)
        && State->TryGetNumberField(TEXT("assets_warmed"), Assets) && Assets > 0;

    if (bShaderCacheValid && !UiShotScreen.Equals(TEXT("ShaderPrewarm"), ESearchCase::IgnoreCase)
        && !FParse::Param(FCommandLine::Get(), TEXT("ForcePrewarm"))
        && FShaderPipelineCache::NumPrecompilesRemaining() == 0
        && PipelineStateCache::GetNumActivePipelinePrecompileTasks() == 0 && !PipelineStateCache::IsPrecaching())
    {
        bSessionShadersWarmed = true;
        PauseShaderFileCache();
        LogShaderStartup(FString::Printf(TEXT("SHADER_PREWARM_SKIPPED_CACHED elapsed_s=%.3f"),
            FPlatformTime::Seconds() - ShaderPrewarmStartSec));
        CompleteStartup();
        return;
    }

    bShaderPrewarmActive = true;
    bShaderPrewarmScreenshot = UiShotScreen.Equals(TEXT("ShaderPrewarm"), ESearchCase::IgnoreCase);
    if (bShaderPrewarmScreenshot)
    {
        UiShotScreen.Reset();
    }
    FShaderPipelineCache::SetBatchMode(FShaderPipelineCache::BatchMode::Fast);
    FShaderPipelineCache::ResumeBatching();
    if (UGameViewportClient* Viewport = GEngine ? GEngine->GameViewport : nullptr)
    {
        bPreviousViewportIgnoreInput = Viewport->IgnoreInput();
        Viewport->SetIgnoreInput(true);
        ShaderPrewarmWidget = CreateCoastalShaderPrewarm(this);
        Viewport->AddViewportWidgetContent(ShaderPrewarmWidget.ToSharedRef(), 1000);
    }
}

void ACareerBridgeGameMode::BuildShaderPrewarmQueue()
{
    const FString Path = FPaths::ProjectContentDir() / ShaderPrewarmManifest;
    const TSharedPtr<FJsonObject> Manifest = ReadShaderJson(Path);
    const TArray<TSharedPtr<FJsonValue>>* Entries = nullptr;
    if (Manifest.IsValid() && Manifest->TryGetArrayField(TEXT("assets"), Entries))
    {
        for (const TSharedPtr<FJsonValue>& Entry : *Entries)
        {
            FString ObjectPath;
            if (Entry && Entry->TryGetString(ObjectPath) && FPackageName::IsValidObjectPath(ObjectPath))
            {
                ShaderPrewarmAssets.AddUnique(FSoftObjectPath(ObjectPath));
            }
            else
            {
                bShaderPrewarmMissingAssets = true;
            }
        }
        if (!ShaderPrewarmAssets.IsEmpty() && !bShaderPrewarmMissingAssets)
        {
            return;
        }
    }

    if (IFileManager::Get().FileExists(*Path))
    {
        UE_LOG(LogTemp, Warning, TEXT("Invalid shader prewarm manifest, using the vehicle catalog: %s"), *Path);
    }
    ShaderPrewarmAssets.Reset();
    bShaderPrewarmMissingAssets = VehicleCatalog.Num() < 8;
    TArray<FString> VehicleIds;
    VehicleCatalog.GetKeys(VehicleIds);
    VehicleIds.Sort();
    for (const FString& Id : VehicleIds)
    {
        const FVehicleVisualAsset& Vehicle = VehicleCatalog.FindChecked(Id);
        ShaderPrewarmAssets.AddUnique(FSoftObjectPath(Vehicle.BodyMeshPath));
        for (const FString& Wheel : Vehicle.WheelMeshPaths)
        {
            if (Wheel.IsEmpty())
            {
                bShaderPrewarmMissingAssets = true;
            }
            else
            {
                ShaderPrewarmAssets.AddUnique(FSoftObjectPath(Wheel));
            }
        }
    }
    for (const TCHAR* Asset : { CockpitShellPath, CockpitWheelPath, CockpitNeedlePath,
        LampMaterialPath, LensMaterialPath, AtmosphereMaterialPath })
    {
        ShaderPrewarmAssets.AddUnique(FSoftObjectPath(Asset));
    }
}

void ACareerBridgeGameMode::TickShaderPrewarm()
{
    const uint32 Remaining = FShaderPipelineCache::NumPrecompilesRemaining();
    const uint32 Async = PipelineStateCache::NumActivePrecacheRequests();
    const uint32 FileRemaining = FShaderPipelineCache::IsPrecompiling() ? FMath::Max(1u, Remaining - FMath::Min(Remaining, Async)) : 0u;
    const int32 PipelineTasks = PipelineStateCache::GetNumActivePipelinePrecompileTasks();
    const bool bAsync = PipelineStateCache::IsPrecaching() || PipelineTasks > 0;
    if (FPlatformTime::Seconds() - ShaderPrewarmStartSec >= ShaderPrewarmLimitSec)
    {
        FinishShaderPrewarm(true, FileRemaining, FMath::Max3(Async, uint32(FMath::Max(0, PipelineTasks)), uint32(bAsync)));
        return;
    }

    if (ShaderPrewarmStage == EShaderPrewarmStage::FileCache)
    {
        const uint32 Outstanding = FMath::Max(Remaining, uint32(bAsync));
        ShaderPrewarmTotal = FMath::Max(ShaderPrewarmTotal, Outstanding);
        ShaderPrewarmCompleted = ShaderPrewarmTotal - Outstanding;
        if (Outstanding == 0)
        {
            if (bShaderCacheValid && !bShaderPrewarmScreenshot && !FParse::Param(FCommandLine::Get(), TEXT("ForcePrewarm")))
            {
                ShaderPrewarmStage = EShaderPrewarmStage::Async;
                ShaderPrewarmFence.BeginFence();
                ShaderPrewarmTotal = 1;
                ShaderPrewarmCompleted = 1;
            }
            else
            {
                BuildShaderPrewarmQueue();
                ShaderPrewarmStage = EShaderPrewarmStage::Assets;
                ShaderPrewarmTotal = ShaderPrewarmAssets.Num();
                ShaderPrewarmCompleted = 0;
            }
        }
        return;
    }

    if (ShaderPrewarmStage == EShaderPrewarmStage::Assets)
    {
        if (ShaderAssetIndex < ShaderPrewarmAssets.Num())
        {
            const FSoftObjectPath& Path = ShaderPrewarmAssets[ShaderAssetIndex];
            if (!ShaderPrewarmLoad)
            {
                ShaderPrewarmLoad = UAssetManager::GetStreamableManager().RequestAsyncLoad(Path);
            }
            if (ShaderPrewarmLoad && !ShaderPrewarmLoad->HasLoadCompleted())
            {
                return;
            }

            UObject* Asset = ShaderPrewarmLoad ? ShaderPrewarmLoad->GetLoadedAsset() : nullptr;
            if (UStaticMesh* Mesh = Cast<UStaticMesh>(Asset))
            {
                LoadedMeshCache.Add(Path.ToString(), Mesh);
                if (!ShaderPrewarmMesh)
                {
                    ShaderPrewarmMesh = NewObject<UStaticMeshComponent>(this, NAME_None, RF_Transient);
                    ShaderPrewarmMesh->SetMobility(EComponentMobility::Movable);
                }
                ShaderPrewarmMesh->SetCastShadow(!Path.GetLongPackageName().Contains(TEXT("/Cockpit/")));
                ShaderPrewarmMesh->SetStaticMesh(Mesh);
                ShaderPrewarmMesh->PrecachePSOs();
                ++ShaderAssetsWarmed;
            }
            else if (UMaterialInterface* Material = Cast<UMaterialInterface>(Asset))
            {
                ShaderPrewarmMaterials.Add(Material);
                FPSOPrecacheParams Params;
                Params.SetMobility(EComponentMobility::Movable);
                Params.bCastShadow = false;
                ShaderMaterialPrecacheEvents.Append(Material->PrecachePSOs(&FLocalVertexFactory::StaticType, Params));
                ++ShaderAssetsWarmed;
            }
            else
            {
                bShaderPrewarmMissingAssets = true;
                UE_LOG(LogTemp, Warning, TEXT("Shader prewarm could not load a mesh or material: %s"), *Path.ToString());
            }
            ShaderPrewarmLoad.Reset();
            ShaderPrewarmCompleted = ++ShaderAssetIndex;

            if (bShaderPrewarmScreenshot && ShaderAssetIndex >= FMath::Max(1, ShaderPrewarmAssets.Num() / 3))
            {
                FScreenshotRequest::RequestScreenshot(FPaths::ProjectSavedDir() / TEXT("ShaderPrewarm.png"), true, false);
                bShaderPrewarmScreenshot = false;
            }
            return;
        }

        ShaderPrewarmStage = EShaderPrewarmStage::Async;
        ShaderPrewarmTotal = 0;
        ShaderPrewarmCompleted = 0;
        ShaderPrewarmFence.BeginFence();
        return;
    }

    ShaderMaterialPrecacheEvents.RemoveAllSwap(
        [](const FGraphEventRef& Event) { return !Event || Event->IsComplete(); }, EAllowShrinking::No);
    const bool bCollecting = !ShaderMaterialPrecacheEvents.IsEmpty() || !ShaderPrewarmFence.IsFenceComplete();
    const uint32 Outstanding = FMath::Max(Remaining, FMath::Max(Async, uint32(bAsync || bCollecting)));
    ShaderPrewarmTotal = FMath::Max(ShaderPrewarmTotal, Outstanding);
    ShaderPrewarmCompleted = ShaderPrewarmTotal - Outstanding;
    ShaderQuietFrames = Outstanding == 0 ? ShaderQuietFrames + 1 : 0;
    if (ShaderQuietFrames >= 3)
    {
        FinishShaderPrewarm(false, FileRemaining, Async);
    }
}

void ACareerBridgeGameMode::FinishShaderPrewarm(bool bTimedOut, uint32 Remaining, uint32 Async)
{
    const bool bSaved = !bTimedOut
        && FShaderPipelineCache::SavePipelineFileCache(FPipelineFileCacheManager::SaveMode::Incremental)
        && HasPersistedShaderPipeline();
    PauseShaderFileCache();
    bSessionShaderPrewarmAttempted = true;

    const uint32 BundledCompiled = SessionBundledCompiled.load(std::memory_order_relaxed);
    const bool bComplete = !bTimedOut && !bShaderPrewarmMissingAssets && ShaderAssetsWarmed > 0;
    if (bComplete && bSaved)
    {
        const TSharedRef<FJsonObject> State = MakeShared<FJsonObject>();
        State->SetNumberField(TEXT("schema_version"), ShaderCacheSchemaVersion);
        State->SetStringField(TEXT("build_stamp"), ShaderBuildStamp);
        State->SetStringField(TEXT("gpu_adapter"), ShaderGpuAdapter);
        State->SetStringField(TEXT("driver_version"), ShaderDriverVersion);
        State->SetNumberField(TEXT("bundled_compiled"), BundledCompiled);
        State->SetNumberField(TEXT("assets_warmed"), ShaderAssetsWarmed);
        FString Contents;
        const FString Path = ShaderCacheStatePath();
        const FString TempPath = Path + TEXT(".") + FGuid::NewGuid().ToString() + TEXT(".tmp");
        if (FJsonSerializer::Serialize(State, TJsonWriterFactory<>::Create(&Contents))
            && FFileHelper::SaveStringToFile(Contents, *TempPath)
            && IFileManager::Get().Move(*Path, *TempPath, true))
        {
            bSessionShadersWarmed = true;
        }
        else
        {
            IFileManager::Get().Delete(*TempPath, false, true);
            LogShaderStartup(TEXT("SHADER_PREWARM_STATE_WRITE_FAILED"));
        }
    }
    if (!bSessionShadersWarmed)
    {
        LogShaderStartup(FString::Printf(
            TEXT("SHADER_PREWARM_INCOMPLETE timed_out=%d missing_assets=%d saved_pipeline=%d remaining_bundled=%u remaining_async=%u"),
            int32(bTimedOut), int32(bShaderPrewarmMissingAssets), int32(bSaved), Remaining, Async));
    }
    else
    {
        LogShaderStartup(FString::Printf(
            TEXT("SHADER_PREWARM_DONE first_run=%d elapsed_s=%.3f bundled_compiled=%u assets_warmed=%d remaining_bundled=%u remaining_async=%d"),
            int32(!bShaderCacheValid), FPlatformTime::Seconds() - ShaderPrewarmStartSec, BundledCompiled,
            ShaderAssetsWarmed, Remaining, int32(Async)));
    }
    RemoveShaderPrewarm();
    CompleteStartup();
}

void ACareerBridgeGameMode::RemoveShaderPrewarm()
{
    if (ShaderPrewarmLoad)
    {
        ShaderPrewarmLoad->CancelHandle();
        ShaderPrewarmLoad.Reset();
    }
    ShaderMaterialPrecacheEvents.Reset();
    ShaderPrewarmMesh = nullptr;
    ShaderPrewarmMaterials.Reset();
    ShaderPrewarmAssets.Reset();
    if (ShaderPrewarmWidget)
    {
        if (UGameViewportClient* Viewport = GEngine ? GEngine->GameViewport : nullptr)
        {
            Viewport->RemoveViewportWidgetContent(ShaderPrewarmWidget.ToSharedRef());
            Viewport->SetIgnoreInput(bPreviousViewportIgnoreInput);
        }
        ShaderPrewarmWidget.Reset();
    }
    bShaderPrewarmActive = false;
}

void ACareerBridgeGameMode::CompleteStartup()
{
    if (bPrewarmOnly)
    {
        if (bSessionShadersWarmed)
        {
            FPlatformMisc::RequestExit(false);
        }
        else
        {
            FPlatformMisc::RequestExitWithStatus(false, 1);
        }
        return;
    }
    if (bRecordPsoTour)
    {
        VehicleCatalog.GetKeys(PsoTourVehicles);
        PsoTourVehicles.Sort();
        ForcedShotCarId.Reset();
        ShotStation = -1.0;
        if (PsoTourVehicles.Num() < 8 || !PlayerCar || !ChaseCamera)
        {
            LogShaderStartup(TEXT("SHADER_PSO_TOUR_FAILED reason=missing_vehicles_or_camera"));
            FPlatformMisc::RequestExitWithStatus(false, 1);
        }
        return;
    }

    if (!bLiveGameHost)
    {
        InitUdpBridge();
    }
    LaunchEmbeddedSimBackend();
    if (bLaunchingRun)
    {
        LaunchRequestTime = FPlatformTime::Seconds();
    }
    MountAtelierHud();
    UpdateInputMode();
}

void ACareerBridgeGameMode::TickPsoTour(float DeltaSeconds)
{
    constexpr float ViewDuration = 0.85f;
    if (PsoTourView == INDEX_NONE || (PsoTourViewFrames >= 12 && PsoTourViewElapsed >= ViewDuration))
    {
        ++PsoTourView;
        PsoTourViewElapsed = 0.0;
        PsoTourViewFrames = 0;
        if (PsoTourView == PsoTourVehicles.Num() * 2)
        {
            // 确保最后一帧的绑定计数已进入 RHI 录制队列。
            FlushRenderingCommands();
            const bool bSaved = FShaderPipelineCache::SavePipelineFileCache(FPipelineFileCacheManager::SaveMode::BoundPSOsOnly);
            LogShaderStartup(FString::Printf(TEXT("SHADER_PSO_TOUR_DONE map=%s cars=%d saved=%d"),
                *ActiveMapId, PsoTourVehicles.Num(), int32(bSaved)));
            if (bSaved)
            {
                FPlatformMisc::RequestExit(false);
            }
            else
            {
                FPlatformMisc::RequestExitWithStatus(false, 1);
            }
            SetActorTickEnabled(false);
            return;
        }

        if (PsoTourView % 2 == 0)
        {
            ApplyActiveVehicleMesh(PsoTourVehicles[PsoTourView / 2]);
            if (LoadedCarId != PsoTourVehicles[PsoTourView / 2])
            {
                LogShaderStartup(FString::Printf(TEXT("SHADER_PSO_TOUR_FAILED car=%s"), *PsoTourVehicles[PsoTourView / 2]));
                FPlatformMisc::RequestExitWithStatus(false, 1);
                SetActorTickEnabled(false);
                return;
            }
        }
        CameraModeIdx = PsoTourView % 2 == 0 ? 0 : 3;
        bCamInitialized = false;
        bPendingCameraCutThisFrame = true;
        LogShaderStartup(FString::Printf(TEXT("SHADER_PSO_TOUR_VIEW map=%s car=%s cockpit=%d"),
            *ActiveMapId, *LoadedCarId, int32(CameraModeIdx == 3)));
    }

    ++PsoTourViewFrames;
    PsoTourViewElapsed += DeltaSeconds;
    RacePhaseCode = 2;
    CarSpeedKph = 72.0;
    SignedSpeedMps = CarSpeedKph / 3.6;
    CarProgressM = DefaultStartStationM() + (PsoTourView + FMath::Min(PsoTourViewElapsed / ViewDuration, 1.0)) * 16.0;
    FCoastSplinePoint Pose = bEndlessTilesActive ? SampleEndlessAnalytical(CarProgressM, 0.0) : SampleSpline(CarProgressM, 0.0);
    if (bEndlessTilesActive)
    {
        UpdateEndlessTileWindow(FMath::FloorToInt64(CarProgressM / TileAdvanceM), false);
        Pose.PosCm.X -= CellShiftCm;
        // 录制专用车流只驱动渲染池，不与物理宿主交换数据。
        LatestTrafficStates.SetNum(MAX_TRAFFIC_CARS);
        TrafficSnapshotReceivedSec = FPlatformTime::Seconds();
        for (int32 Index = 0; Index < MAX_TRAFFIC_CARS; ++Index)
        {
            FTrafficCarState& State = LatestTrafficStates[Index];
            const FCoastSplinePoint TrafficPose = SampleEndlessAnalytical(
                CarProgressM + 15.0 + 8.0 * (Index / 3), 3.75 * (Index % 3 - 1));
            State.WorldPosCm = TrafficPose.PosCm;
            State.Rot = FRotator(0.0, TrafficPose.YawDeg, 0.0);
            State.SpeedMps = SignedSpeedMps;
            State.TrafficId = Index;
            State.bBraking = PsoTourViewElapsed < 0.4;
            State.bSigL = Index % 2 == 0;
            State.bSigR = !State.bSigL;
        }
    }
    CarPosCm = Pose.PosCm;
    CarRot = FRotator(0.0, Pose.YawDeg, 0.0);
    CarRenderQuat = CarRot.Quaternion();
    PlayerCar->SetActorLocationAndRotation(CarPosCm, CarRenderQuat, false, nullptr,
        bPendingCameraCutThisFrame ? ETeleportType::TeleportPhysics : ETeleportType::None);
    const bool bBraking = PsoTourViewElapsed < 0.4;
    UpdateWheelVisuals(DeltaSeconds);
    UpdateCockpitVisuals(DeltaSeconds);
    UpdateTrafficVisuals(DeltaSeconds);
    UpdateCamera(DeltaSeconds);
    ApplyPendingCameraCut();
    UpdatePlayerLamps(bBraking);
    UpdateAtmosphereRuntimeFx(DeltaSeconds, bBraking);
}

void ACareerBridgeGameMode::BeginPlay()
{
    Super::BeginPlay();
    InitializeDefaultMapCatalog();

    const TCHAR* CmdLine = FCommandLine::Get();
    FParse::Value(CmdLine, TEXT("CareerShot="), ShotStation);
    FParse::Value(CmdLine, TEXT("ShotStation="), ShotStation);
    FParse::Value(CmdLine, TEXT("ShotTag="), ShotTag);
    FParse::Value(CmdLine, TEXT("UiShot="), UiShotScreen);
    FParse::Value(CmdLine, TEXT("UiShotTab="), UiShotTab);
    FParse::Value(CmdLine, TEXT("DriveShot="), DriveShotSeconds);
    FParse::Value(CmdLine, TEXT("DriveSpeed="), DriveShotTargetKph);
    FParse::Value(CmdLine, TEXT("DriveBrake="), DriveShotBrakeSeconds);
    bDriveShotWaitSignals = FParse::Param(CmdLine, TEXT("DriveShotWaitSignals"));
    FParse::Value(CmdLine, TEXT("CarId="), ForcedShotCarId);
    FParse::Value(CmdLine, TEXT("WeatherChapter="), RequestedWeatherChapter);
    bRequestedWeatherLightning = FParse::Param(CmdLine, TEXT("WeatherLightning"));
    double InitGarageOrbit = 0.0;
    if (FParse::Value(CmdLine, TEXT("GarageOrbit="), InitGarageOrbit))
    {
        ManualOrbitDeg = InitGarageOrbit;
        SmoothOrbitDeg = InitGarageOrbit;
    }
    int32 InitGarageTab = -1;
    if (FParse::Value(CmdLine, TEXT("GarageTab="), InitGarageTab) && InitGarageTab >= 0 && InitGarageTab <= 3)
    {
        GarageSubTab = InitGarageTab;
    }
    bPrewarmOnly = FParse::Param(CmdLine, TEXT("PrewarmOnly"));
    bRecordPsoTour = !bPrewarmOnly && FParse::Param(CmdLine, TEXT("RecordPSOTour"));
    if (bRecordPsoTour && !FParse::Param(CmdLine, TEXT("logPSO")))
    {
        LogShaderStartup(TEXT("SHADER_PSO_TOUR_FAILED reason=missing_logPSO"));
        FPlatformMisc::RequestExitWithStatus(false, 1);
        return;
    }
    bPerfBench = FParse::Param(CmdLine, TEXT("PerfBench"));
#if !UE_BUILD_SHIPPING
    bPerfProfileGpuPending = FParse::Param(CmdLine, TEXT("PerfProfileGpu"));
    bPerfBench |= bPerfProfileGpuPending;
#endif
    bPerfEndless = bPerfBench && FParse::Param(CmdLine, TEXT("PerfEndless"));
    FParse::Value(CmdLine, TEXT("PerfTag="), PerfTag);
    if (bPerfBench || !UiShotScreen.IsEmpty() || DriveShotSeconds > 0.0 || ShotStation >= 0.0)
    {
        FParse::Value(CmdLine, TEXT("ResX="), PerfRequestedSize.X);
        FParse::Value(CmdLine, TEXT("ResY="), PerfRequestedSize.Y);
    }
    if (bPerfBench)
    {
        FParse::Value(CmdLine, TEXT("PerfScreenPct="), PerfScreenPct);
        PerfScreenPct = PerfScreenPct == 85 ? 85 : 100;
        PerfSamples.Reserve(bPerfEndless ? 2700 : 1300);
    }
    int32 SavedCamMode = 0;
    if (GConfig && GConfig->GetInt(TEXT("/Script/CoastalCareerUE.CoastalSettings"), TEXT("CameraModeIdx"), SavedCamMode, GGameUserSettingsIni))
    {
        CameraModeIdx = FMath::Clamp(SavedCamMode, 0, 3);
        bDriverCam = (CameraModeIdx == 3);
    }
    double SavedDeadzone = 0.10;
    if (GConfig && GConfig->GetDouble(TEXT("/Script/CoastalCareerUE.CoastalSettings"), TEXT("GamepadDeadzone"), SavedDeadzone, GGameUserSettingsIni))
    {
        GamepadDeadzone = FMath::Clamp(SavedDeadzone, 0.0, 0.30);
    }
    double SavedExponent = 1.50;
    if (GConfig && GConfig->GetDouble(TEXT("/Script/CoastalCareerUE.CoastalSettings"), TEXT("GamepadSteerExponent"), SavedExponent, GGameUserSettingsIni))
    {
        GamepadSteerExponent = FMath::Clamp(SavedExponent, 1.0, 2.5);
    }
    if (FParse::Param(CmdLine, TEXT("DriverCam")))
    {
        bDriverCam = true;
    }
    int32 CliCamMode = -1;
    if (FParse::Value(CmdLine, TEXT("CamMode="), CliCamMode) && CliCamMode >= 0 && CliCamMode <= 3)
    {
        CameraModeIdx = CliCamMode;
        bDriverCam = (CameraModeIdx == 3);
    }
    else if (FParse::Param(CmdLine, TEXT("DriverCam")))
    {
        CameraModeIdx = 3;
    }
    bLiveGameHost = FParse::Param(CmdLine, TEXT("LiveGameHost"));
    bShowHudInShot = FParse::Param(CmdLine, TEXT("ShowHud"));
    bHudHintsManualOverride = FParse::Param(CmdLine, TEXT("ShowHudHints"));
    FParse::Value(CmdLine, TEXT("CaptureCameraDir="), CaptureCameraDir);
    if (FParse::Value(CmdLine, TEXT("CaptureFps="), CaptureFps))
    {
        CaptureFps = FMath::Clamp(CaptureFps, 1.0, 30.0);
    }

    // 解析跨关卡 URL Options 与命令行启动意图（URL Options 优先于进程启动命令行）
    FString CliMapId, CliEventId, CliRunMode, CliScreen, CliTrafficDensity;
    int32 CliAutoStart = 0;
    FParse::Value(CmdLine, TEXT("MapId="), CliMapId);
    FParse::Value(CmdLine, TEXT("EventId="), CliEventId);
    FParse::Value(CmdLine, TEXT("RunMode="), CliRunMode);
    FParse::Value(CmdLine, TEXT("Screen="), CliScreen);
    FParse::Value(CmdLine, TEXT("TrafficDensity="), CliTrafficDensity);
    FParse::Value(CmdLine, TEXT("AutoStart="), CliAutoStart);
    if (bPerfEndless)
    {
        if (CliMapId.IsEmpty())
        {
            CliMapId = TEXT("coastal-corridor");
        }
        CliRunMode = TEXT("endless");
        CliTrafficDensity = TEXT("busy");
        CliAutoStart = 0;
    }

    const FString OptMapId = UGameplayStatics::ParseOption(OptionsString, TEXT("MapId"));
    const FString OptEventId = UGameplayStatics::ParseOption(OptionsString, TEXT("EventId"));
    const FString OptRunMode = UGameplayStatics::ParseOption(OptionsString, TEXT("RunMode"));
    const FString OptScreen = UGameplayStatics::ParseOption(OptionsString, TEXT("Screen"));
    const FString OptTrafficDensity = UGameplayStatics::ParseOption(OptionsString, TEXT("TrafficDensity"));
    const FString OptAutoStart = UGameplayStatics::ParseOption(OptionsString, TEXT("AutoStart"));
    const bool bAlreadyRedirected = (UGameplayStatics::ParseOption(OptionsString, TEXT("Redirected")) == TEXT("1"));

    // 若通过命令行 -MapId=... 启动但当前处于默认关卡，自动跳转一次到目标 .umap（支持直接拍任意地图！）
    if (!bAlreadyRedirected && OptMapId.IsEmpty() && !CliMapId.IsEmpty())
    {
        if (const FSimMapItem* RequestedMap = FindMapById(CliMapId); RequestedMap && RequestedMap->Id == CliMapId)
        {
            if (!IsOnUeLevel(RequestedMap->UeLevel))
            {
                SwitchToLevel(
                    RequestedMap->UeLevel,
                    RequestedMap->Id,
                    CliEventId.IsEmpty() ? RequestedMap->DefaultEventId : CliEventId,
                    CliRunMode.IsEmpty() ? TEXT("free_drive") : CliRunMode,
                    CliAutoStart != 0,
                    CliScreen.IsEmpty() ? TEXT("Home") : CliScreen,
                    CliTrafficDensity);
                return;
            }
        }
    }

    // 确定当前关卡对应的 MapId / EventId / RunMode / TrafficDensity / AutoStart / Screen
    const FSimMapItem* LevelMap = FindMapByLevel(CurrentUeLevelShortName());
    if (!OptMapId.IsEmpty())
    {
        LaunchMapId = OptMapId;
    }
    else if (LevelMap)
    {
        LaunchMapId = LevelMap->Id;
    }
    else if (!CliMapId.IsEmpty())
    {
        LaunchMapId = CliMapId;
    }
    else
    {
        LaunchMapId = TEXT("coastal-corridor");
    }

    ActiveMapId = LaunchMapId;
    SelectedMapId = ActiveMapId;
    if (ActiveMapId == TEXT("coastal-corridor") || ActiveMapId == TEXT("mountain-touge") || ActiveMapId == TEXT("metro-interchange"))
    {
        SelectedEndlessMapId = ActiveMapId;
    }
    ApplyActiveMapMetaFromCatalog();

    LaunchTrafficDensity = !OptTrafficDensity.IsEmpty() ? OptTrafficDensity : CliTrafficDensity;
    if (LaunchTrafficDensity == TEXT("light") || LaunchTrafficDensity == TEXT("normal") || LaunchTrafficDensity == TEXT("busy"))
    {
        TrafficDensity = LaunchTrafficDensity;
    }

    LaunchEventId = !OptEventId.IsEmpty() ? OptEventId : CliEventId;
    if (LaunchEventId.IsEmpty() && LevelMap && !LevelMap->DefaultEventId.IsEmpty())
    {
        LaunchEventId = LevelMap->DefaultEventId;
    }
    if (!LaunchEventId.IsEmpty())
    {
        SelectedEventId = LaunchEventId;
        ApplyDefaultEventSpec(LaunchEventId);
    }

    LaunchRunMode = !OptRunMode.IsEmpty() ? OptRunMode : CliRunMode;
    if (bPerfEndless)
    {
        LaunchRunMode = TEXT("endless");
        LaunchTrafficDensity = TEXT("busy");
        TrafficDensity = LaunchTrafficDensity;
    }
    if (!LaunchRunMode.IsEmpty())
    {
        RunMode = LaunchRunMode;
        bEndlessChallenge = (LaunchRunMode == TEXT("distance_challenge"));
    }

    const int32 AutoStartCode = (!OptAutoStart.IsEmpty()) ? FCString::Atoi(*OptAutoStart) : CliAutoStart;
    const bool bWantAutoStart = (AutoStartCode != 0);
    if (AutoStartCode >= 2 && AutoStartCode <= 6)
    {
        PendingAiAutoAction = AutoStartCode;
        PendingAiScenarioId = UGameplayStatics::ParseOption(OptionsString, TEXT("AiScenario"));
        if (PendingAiScenarioId.IsEmpty()) FParse::Value(CmdLine, TEXT("AiScenario="), PendingAiScenarioId);
        PendingAiSurfaceId = UGameplayStatics::ParseOption(OptionsString, TEXT("AiSurface"));
        if (PendingAiSurfaceId.IsEmpty()) FParse::Value(CmdLine, TEXT("AiSurface="), PendingAiSurfaceId);
        PendingAiChallengeId = UGameplayStatics::ParseOption(OptionsString, TEXT("AiChallenge"));
        if (PendingAiChallengeId.IsEmpty()) FParse::Value(CmdLine, TEXT("AiChallenge="), PendingAiChallengeId);
        PendingAiStylePreset = UGameplayStatics::ParseOption(OptionsString, TEXT("AiStyle"));
        if (PendingAiStylePreset.IsEmpty()) FParse::Value(CmdLine, TEXT("AiStyle="), PendingAiStylePreset);
        PendingAiInitMode = UGameplayStatics::ParseOption(OptionsString, TEXT("AiInit"));
        if (PendingAiInitMode.IsEmpty()) FParse::Value(CmdLine, TEXT("AiInit="), PendingAiInitMode);
        const FString OptAiTraffic = UGameplayStatics::ParseOption(OptionsString, TEXT("AiTraffic"));
        PendingAiTraffic = OptAiTraffic.IsEmpty() ? 6 : FCString::Atoi(*OptAiTraffic);
    }
    if (bWantAutoStart && !bPerfEndless && ShotStation < 0.0 && !bLiveGameHost)
    {
        bPendingAutoStart = true;
        bLaunchingRun = true;
        LaunchRequestTime = FPlatformTime::Seconds();
    }

    EAtelierScreen ParsedScreen = EAtelierScreen::Home;
    if (!OptScreen.IsEmpty() && ParseScreenToken(OptScreen, ParsedScreen))
    {
        CurrentScreen = ParsedScreen;
    }
    else if (!UiShotScreen.IsEmpty() && ParseScreenToken(UiShotScreen, ParsedScreen))
    {
        CurrentScreen = ParsedScreen;
    }
    else if (!CliScreen.IsEmpty() && ParseScreenToken(CliScreen, ParsedScreen))
    {
        CurrentScreen = ParsedScreen;
    }

    InitEndlessTilePools();
    LoadSplineFallback();
    LoadVehicleManifest();
    LoadVehicleLampLayout();
    PrepareLampMaterials();
    // 三大旗舰世界均支持车流巡航/生涯车流，始终预热交通车渲染池，杜绝“物理有车、画面隐形”！
    PrewarmTrafficPool();
    if (bLiveGameHost && !bRecordPsoTour && !bPrewarmOnly)
    {
        InitUdpBridge();
    }

    if (GEngine)
    {
        GEngine->bEnableOnScreenDebugMessages = false;
        GEngine->ClearOnScreenDebugMessages();
    }

    TArray<AActor*> Actors;
    UGameplayStatics::GetAllActorsWithTag(this, TEXT("HeroCar"), Actors);
    if (Actors.Num() > 0)
    {
        PlayerCar = Cast<AStaticMeshActor>(Actors[0]);
    }
    if (!PlayerCar)
    {
        for (TActorIterator<AStaticMeshActor> It(GetWorld()); It; ++It)
        {
            if (AStaticMeshActor* Cand = *It; Cand && Cand->GetName().Contains(TEXT("HeroCar"), ESearchCase::IgnoreCase))
            {
                PlayerCar = Cand;
                break;
            }
        }
    }
    if (!PlayerCar)
    {
        FActorSpawnParameters SpawnParams;
        SpawnParams.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
        PlayerCar = GetWorld()->SpawnActor<AStaticMeshActor>(AStaticMeshActor::StaticClass(), FVector::ZeroVector, FRotator::ZeroRotator, SpawnParams);
        if (PlayerCar)
        {
            PlayerCar->Tags.AddUnique(TEXT("HeroCar"));
        }
    }
    if (PlayerCar)
    {
        if (UStaticMeshComponent* BodyComp = PlayerCar->GetStaticMeshComponent())
        {
            BodyComp->SetMobility(EComponentMobility::Movable);
            BodyComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
        }
        EnsureCockpitComponents();
        ApplyActiveVehicleMesh(ForcedShotCarId.IsEmpty() ? ActiveCarId : ForcedShotCarId);
    }

    bool bLevelOverridesExposure = false;
    for (TActorIterator<APostProcessVolume> It(GetWorld()); It; ++It)
    {
        if (APostProcessVolume* PPV = *It; PPV && PPV->bEnabled && PPV->bUnbound)
        {
            if (PPV->Settings.bOverride_AutoExposureBias || PPV->Settings.bOverride_AutoExposureMethod)
            {
                bLevelOverridesExposure = true;
                break;
            }
        }
    }

    ChaseCamera = GetWorld()->SpawnActor<ACameraActor>();
    UCameraComponent* Camera = ChaseCamera->GetCameraComponent();
    Camera->SetFieldOfView(float(BaseFovDeg));
    Camera->SetConstraintAspectRatio(false);
    {
        // 三大旗舰世界统一由物理相机曝光（ISO 100 / 1/125s / f/2.75）驱动，与全局动态天时 SunIntensity/ExposureBias 100% 匹配
        Camera->PostProcessBlendWeight = 1.0f;
        FPostProcessSettings& PP = Camera->PostProcessSettings;
        PP.bOverride_AutoExposureMethod = true;
        PP.AutoExposureMethod = AEM_Manual;
        PP.bOverride_AutoExposureApplyPhysicalCameraExposure = true;
        PP.AutoExposureApplyPhysicalCameraExposure = true;
        PP.bOverride_CameraISO = true;
        PP.CameraISO = 100.0f;
        PP.bOverride_CameraShutterSpeed = true;
        PP.CameraShutterSpeed = 125.0f;
        PP.bOverride_DepthOfFieldFstop = true;
        PP.DepthOfFieldFstop = 2.75f;
        PP.bOverride_AutoExposureBias = true;
        PP.AutoExposureBias = 1.28f;
    }

    if (APlayerController* PC = GetWorld()->GetFirstPlayerController())
    {
        PC->SetViewTarget(ChaseCamera);
        PC->ConsoleCommand(TEXT("DisableAllScreenMessages"));
    }

    ApplyWindowTitle();
    SyncCurrentGraphicsFromEngine();
    OptimizeSceneActors();
    ApplyMapAtmosphereProfile();

    const double InitStation = (ShotStation >= 0.0)
        ? ShotStation
        : ((RunMode == TEXT("career") && bWantAutoStart) ? CareerStartProgressM : DefaultStartStationM());
    FCoastSplinePoint StartPt = bEndlessTilesActive
        ? SampleEndlessAnalytical(InitStation, 0.0)
        : SampleSpline(InitStation, 0.0);
    if (bEndlessTilesActive && TileAdvanceM > 1.0)
    {
        const int64 InitCell = FMath::FloorToInt64((StartPt.PosCm.X / 100.0) / TileAdvanceM);
        UpdateEndlessTileWindow(InitCell, true);
        StartPt.PosCm.X -= CellShiftCm;
    }
    CarPosCm = StartPt.PosCm;
    CarRot = FRotator(0.0, StartPt.YawDeg, 0.0);
    CarRenderQuat = CarRot.Quaternion();
    SimTargetPosCm = CarPosCm;
    SimTargetQuat = CarRenderQuat;
    SmoothedCamYawDeg = CarRot.Yaw;
    if (PlayerCar)
    {
        PlayerCar->SetActorLocationAndRotation(CarPosCm, CarRot, false, nullptr,
            bPendingCameraCutThisFrame ? ETeleportType::TeleportPhysics : ETeleportType::None);
    }
    UpdateCamera(0.016f);
    ApplyPendingCameraCut();
    UpdateCareerMarkers();
    UpdateAtmosphereRuntimeFx(0.016f, false);
    BeginShaderPrewarm();
}

void ACareerBridgeGameMode::EndPlay(const EEndPlayReason::Type EndPlayReason)
{
    CareerWorldCallouts.Reset();
    CareerMarkerComps.Reset();
    CareerMarkerMIDs.Reset();
    CareerMarkerCache.Reset();
    CareerMarkerRoot = nullptr;
    bAnyCareerMarkerVisible = false;
    bAnyTrafficVisible = false;
    bAnyAiFleetVisible = false;
    bAnyAdsDebugVisible = false;
    bAnyMetroStreetLightVisible = false;
    bAnyMetroTunnelLightVisible = false;
    MetroFixedStreetLightPosCm.Reset();
    MetroFixedTunnelLightPosCm.Reset();
    WeatherLeafISM = nullptr;
    WeatherRainISM = nullptr;
    WeatherBoltISM = nullptr;
    WeatherSprayISM = nullptr;
    WeatherFxRoot = nullptr;
    LeafParticles.Reset();
    RainParticles.Reset();
    SprayParticles.Reset();
    LightningBoltTransforms.Reset();
    LastCloudStorm = -1.0f;
    LastCloudCoverage = -99.0f;
    LastCloudDensity = -1.0f;
    LastCloudFlash = -1.0f;
    MorningTilePool.Reset();
    for (int32 i = 0; i < 4; ++i)
    {
        AmberTilePools[i].Reset();
    }
    LatestTrafficStates.Reset();
    for (int32 i = 0; i < MAX_TRAFFIC_CARS; ++i)
    {
        TrafficPool[i].BodyActor = nullptr;
        for (int32 w = 0; w < 4; ++w)
        {
            TrafficPool[i].WheelComps[w] = nullptr;
        }
        TrafficPool[i].PaintMIDs.Reset();
    }
    LatestAiFleetStates.Reset();
    for (int32 i = 0; i < MAX_AI_FLEET_CARS; ++i)
    {
        AiFleetPool[i].BodyActor = nullptr;
        for (int32 w = 0; w < 4; ++w)
        {
            AiFleetPool[i].WheelComps[w] = nullptr;
        }
        AiFleetPool[i].PaintMIDs.Reset();
    }
    UnmountAtelierHud();
    ShutdownEmbeddedSimBackend();
    ShutdownUdpBridge();
    FCoastalAtelierAssets::Get().Shutdown();
    Super::EndPlay(EndPlayReason);
}

void ACareerBridgeGameMode::ApplyPendingCameraCut()
{
    if (!bPendingCameraCutThisFrame)
    {
        return;
    }
    if (APlayerController* PC = GetWorld()->GetFirstPlayerController(); PC && PC->PlayerCameraManager)
    {
        PC->PlayerCameraManager->SetGameCameraCutThisFrame();
    }
    bPendingCameraCutThisFrame = false;
    bTileRebasedThisFrame = false;
}

void ACareerBridgeGameMode::UpdateCamera(float DeltaSeconds)
{
    if (!ChaseCamera)
    {
        return;
    }

    const float Dt = FMath::Clamp(DeltaSeconds, 0.0005f, 0.05f);
    if (UCameraComponent* Camera = ChaseCamera->GetCameraComponent())
    {
        const bool bInDrivingView = (RacePhaseCode == 1 || RacePhaseCode == 2 || ShotStation >= 0.0);
        const double ModeFovOffset = (!bInDrivingView) ? 0.0
            : (CameraModeIdx == 1 ? 2.5 : (CameraModeIdx == 2 ? 5.0 : (CameraModeIdx == 3 ? 4.0 : 0.0)));
        const double SpeedBoost = (bDynamicFov && RacePhaseCode == 2)
            ? FMath::Clamp((CarSpeedKph - 45.0) / 165.0, 0.0, 1.0) * (CameraModeIdx == 3 ? 4.0 : 6.0)
            : 0.0;
        const float TargetFov = float(FMath::Clamp(BaseFovDeg + ModeFovOffset + SpeedBoost, 60.0, 88.0));
        const float FovAlpha = 1.0f - FMath::Exp(-6.0f * Dt);
        Camera->SetFieldOfView(FMath::Lerp(Camera->FieldOfView, TargetFov, FovAlpha));
    }

    if (ShotStation < 0.0 && !bLiveGameHost && RacePhaseCode == 0)
    {
        const bool bInGarage = (CurrentScreen == EAtelierScreen::Garage);
        if (!bInGarage)
        {
            MenuOrbitAngle += Dt * 0.12;
        }
        const double TrackAlpha = 1.0 - FMath::Exp(-(bInGarage ? 12.0 : 6.0) * double(Dt));
        SmoothOrbitDeg = FMath::Lerp(SmoothOrbitDeg, ManualOrbitDeg, TrackAlpha);
        SmoothGaragePitchDeg = FMath::Lerp(SmoothGaragePitchDeg, bInGarage ? GaragePitchDeg : 13.0, TrackAlpha);
        SmoothGarageDistCm = FMath::Lerp(SmoothGarageDistCm, bInGarage ? GarageOrbitDistCm : 620.0, TrackAlpha);

        // 车库默认 3/4 斜前英雄视角，取消自动摇摆；绕车辆中心纯球面旋转，并沿相机自身右向量偏移构图，
        // 保证 360° 任意角度整车均完整落在左侧展示舞台黄金视觉中心，永不被右侧菜单栏遮挡或切边。
        const double SwayDeg = bInGarage ? 0.0 : FMath::Sin(MenuOrbitAngle) * 5.0;
        const double AzimDeg = CarRot.Yaw - (bInGarage ? 42.0 : 48.0) + SmoothOrbitDeg + SwayDeg;
        const double AzimRad = FMath::DegreesToRadians(AzimDeg);
        const double PitchRad = FMath::DegreesToRadians(SmoothGaragePitchDeg);
        const double HorizR = SmoothGarageDistCm * FMath::Cos(PitchRad);
        const double VertZ = SmoothGarageDistCm * FMath::Sin(PitchRad);

        const FVector CarCenter = CarPosCm + FVector(0.0, 0.0, 68.0);
        const FVector Radial(FMath::Cos(AzimRad) * HorizR, FMath::Sin(AzimRad) * HorizR, VertZ);
        const FVector ViewFwd(-FMath::Cos(AzimRad), -FMath::Sin(AzimRad), 0.0);
        const FVector CamRight = FVector::CrossProduct(FVector::UpVector, ViewFwd).GetSafeNormal();

        const double RightRatio = bInGarage ? 0.155 : 0.135;
        const FVector TargetPos = CarCenter + Radial + CamRight * (SmoothGarageDistCm * (RightRatio - 0.02));
        const FVector TargetLook = CarCenter + CamRight * (SmoothGarageDistCm * RightRatio) + FVector(0.0, 0.0, -14.0);
        if (!bCamInitialized)
        {
            CamPosCm = TargetPos;
            CamLookCm = TargetLook;
            bCamInitialized = true;
        }
        else
        {
            const float Alpha = 1.0f - FMath::Exp(-(bInGarage ? 12.0f : 5.5f) * Dt);
            CamPosCm = FMath::Lerp(CamPosCm, TargetPos, Alpha);
            CamLookCm = FMath::Lerp(CamLookCm, TargetLook, Alpha);
        }
        ChaseCamera->SetActorLocationAndRotation(CamPosCm, (CamLookCm - CamPosCm).Rotation());
        return;
    }

    if (ShotStation >= 0.0 && FParse::Param(FCommandLine::Get(), TEXT("FrontView")))
    {
        const double Angle = FMath::DegreesToRadians(CarRot.Yaw - 38.0);
        const FVector Offset(FMath::Cos(Angle) * 440.0, FMath::Sin(Angle) * 440.0, 145.0);
        CamPosCm = CarPosCm + Offset;
        CamLookCm = CarPosCm + FVector(0.0, 0.0, 68.0);
        bCamInitialized = true;
        ChaseCamera->SetActorLocationAndRotation(CamPosCm, (CamLookCm - CamPosCm).Rotation());
        return;
    }

    const bool bInDrivingControl = (RacePhaseCode == 2 && ShotStation < 0.0);
    RearViewBlend = bInDrivingControl
        ? FMath::Clamp(RearViewBlend + (bRearViewHeld ? 1.0 : -1.0) * Dt / 0.18, 0.0, 1.0)
        : 0.0;
    const double RearViewYaw = 180.0 * RearViewBlend * RearViewBlend * (3.0 - 2.0 * RearViewBlend);

    const bool bSnapCam = !bCamInitialized || LastDrivingCameraMode != CameraModeIdx
        || ShotStation >= 0.0 || RacePhaseCode <= 1;
    LastDrivingCameraMode = CameraModeIdx;
    if (bSnapCam)
    {
        SmoothedCamYawDeg = CarRot.Yaw;
    }
    else
    {
        const double YawDelta = FMath::FindDeltaAngleDegrees(SmoothedCamYawDeg, CarRot.Yaw);
        const double YawAlpha = 1.0 - FMath::Exp(-9.0 * double(Dt));
        SmoothedCamYawDeg += YawDelta * YawAlpha;
    }

    // 四档实用视角：0=标准追车, 1=远景追车(拉远视野), 2=宽广远景(超远高视野), 3=3D 驾驶舱第一人称(带转动方向盘与实时双圆仪表盘)
    if (CameraModeIdx == 3)
    {
        const FString& EffectiveId = !LoadedCarId.IsEmpty()
            ? LoadedCarId
            : (!ForcedShotCarId.IsEmpty() ? ForcedShotCarId : ActiveCarId);
        const FCockpitViewProfile& Profile = ResolveCockpitViewProfile(EffectiveId);
        const FVector LocalEye = Profile.LocalEyeCm + FVector(0.0, 0.0, Profile.CockpitOffsetZCm);
        const FVector EyeWorld = CarPosCm + CarRenderQuat.RotateVector(LocalEye);
        const double AttitudeAlpha = 1.0 - FMath::Exp(-24.0 * double(Dt));
        const auto SmoothTilt = [bSnapCam, AttitudeAlpha](double Previous, double Target)
        {
            const double Delta = FMath::FindDeltaAngleDegrees(Previous, Target);
            return bSnapCam ? Target : Target - FMath::Clamp(Delta * (1.0 - AttitudeAlpha), -1.5, 1.5);
        };
        SmoothedCockpitPitch = SmoothTilt(SmoothedCockpitPitch, CarRot.Pitch);
        SmoothedCockpitRoll = SmoothTilt(SmoothedCockpitRoll, CarRot.Roll);
        const FQuat ViewQ = FRotator(SmoothedCockpitPitch, CarRot.Yaw, SmoothedCockpitRoll).Quaternion();
        const double CockpitPitchDeg = FMath::Lerp(Profile.PitchDeg, -1.6, RearViewBlend);
        const FRotator EyeRot = (ViewQ * FRotator(CockpitPitchDeg, RearViewYaw, 0.0).Quaternion()).Rotator();
        CamPosCm = EyeWorld;
        CamLookCm = EyeWorld + EyeRot.Vector() * 2200.0;
        bCamInitialized = true;
        ChaseCamera->SetActorLocationAndRotation(CamPosCm, EyeRot);
        return;
    }

    const bool bSpectatorArena = (AiArenaMode == TEXT("live_evo") || AiArenaMode == TEXT("grand_prix"));
    static const double ChaseDistCm[3] = { 645.0, 885.0, 1150.0 };
    static const double ChaseHeightCm[3] = { 225.0, 295.0, 385.0 };
    static const double ChaseLookDistCm[3] = { 1850.0, 2500.0, 3150.0 };
    static const double ChaseLookHeightCm[3] = { 110.0, 105.0, 95.0 };
    // 群车演化与 6 车锦标赛采用更高更广的航拍观战视角，清晰俯瞰全车群弯道博弈与淘汰过程
    static const double ArenaDistCm[3] = { 1380.0, 1850.0, 740.0 };
    static const double ArenaHeightCm[3] = { 620.0, 1150.0, 260.0 };
    static const double ArenaLookDistCm[3] = { 1150.0, 1250.0, 1950.0 };
    static const double ArenaLookHeightCm[3] = { 70.0, 35.0, 100.0 };
    const int32 ModeIdx = FMath::Clamp(CameraModeIdx, 0, 2);

    const double ZAlpha = 1.0 - FMath::Exp(-16.0 * double(Dt));
    SmoothedCamZ = bSnapCam ? CarPosCm.Z : CarPosCm.Z
        + FMath::Clamp((SmoothedCamZ - CarPosCm.Z) * (1.0 - ZAlpha), -18.0, 18.0);
    FVector CameraBase = CarPosCm;
    CameraBase.Z = SmoothedCamZ;
    const FVector Forward = FRotator(0.0, SmoothedCamYawDeg + RearViewYaw, 0.0).Vector();
    const double UseDist = bSpectatorArena ? ArenaDistCm[ModeIdx] : ChaseDistCm[ModeIdx];
    const double UseHeight = bSpectatorArena ? ArenaHeightCm[ModeIdx] : ChaseHeightCm[ModeIdx];
    const double UseLookDist = bSpectatorArena ? ArenaLookDistCm[ModeIdx] : ChaseLookDistCm[ModeIdx];
    const double UseLookHeight = bSpectatorArena ? ArenaLookHeightCm[ModeIdx] : ChaseLookHeightCm[ModeIdx];
    CamPosCm = CameraBase - Forward * UseDist + FVector(0.0, 0.0, UseHeight);
    CamLookCm = CameraBase + Forward * UseLookDist + FVector(0.0, 0.0, UseLookHeight);
    bCamInitialized = true;
    ChaseCamera->SetActorLocationAndRotation(CamPosCm, (CamLookCm - CamPosCm).Rotation());
}

void ACareerBridgeGameMode::UpdatePerfEndlessDriving()
{
    static constexpr double LaneOffsets[] = { -2.35, 0.0, 2.35 };
    constexpr double SafeLateralM = 3.2;
    constexpr double LookaheadM = 65.0;
    constexpr double SideClearanceM = 12.0;
    const FVector PlayerWorld = SimTargetPosCm + FVector(CellShiftCm, 0.0, 0.0);
    const double StationM = DefaultStartStationM() + CarProgressM;
    const FCoastSplinePoint Center = SampleEndlessAnalytical(StationM, 0.0);
    const FVector Forward = FRotator(0.0, Center.YawDeg, 0.0).Vector();
    const FVector Right(-Forward.Y, Forward.X, 0.0);
    const double PlayerLateral = FVector::DotProduct(PlayerWorld - Center.PosCm, Right) / 100.0;
    const double LateralSpeedMps = FVector::DotProduct(SimTargetVelCm, Right) / 100.0;
    const double SpeedMps = CarSpeedKph / 3.6;
    const double PredictedLateral = PlayerLateral + 0.65 * LateralSpeedMps;
    double FrontGap[3] = { LookaheadM, LookaheadM, LookaheadM };
    double ClosingSpeed[3] = {};
    bool bSideClear[3] = { true, true, true };

    for (const FTrafficCarState& State : LatestTrafficStates)
    {
        const double AlongM = FVector::DotProduct(State.WorldPosCm - PlayerWorld, Forward) / 100.0;
        if (AlongM < -SideClearanceM || AlongM >= LookaheadM)
        {
            continue;
        }

        // Resolve lateral offset against the road at the traffic car, including on bends.
        const FCoastSplinePoint TrafficCenter = SampleEndlessAnalytical(StationM + AlongM, 0.0);
        const FVector TrafficRight = FRotator(0.0, TrafficCenter.YawDeg + 90.0, 0.0).Vector();
        const double LateralM = FVector::DotProduct(State.WorldPosCm - TrafficCenter.PosCm, TrafficRight) / 100.0;
        for (int32 Lane = 0; Lane < UE_ARRAY_COUNT(LaneOffsets); ++Lane)
        {
            if (FMath::Abs(LateralM - LaneOffsets[Lane]) >= 2.15)
            {
                continue;
            }
            if (FMath::Abs(AlongM) < SideClearanceM)
            {
                bSideClear[Lane] = false;
            }
            if (AlongM > 0.0 && AlongM < FrontGap[Lane])
            {
                FrontGap[Lane] = AlongM;
                ClosingSpeed[Lane] = SpeedMps - State.SpeedMps;
            }
        }
    }

    const bool bRecovering = CarSpeedKph < 40.0 || FMath::Abs(PredictedLateral) >= SafeLateralM;
    const bool bReachedTarget = FMath::Abs(PlayerLateral - LaneOffsets[PerfTargetLane]) < 1.1;
    if (bRecovering)
    {
        PerfTargetLane = 1;
    }
    else if (PerfTargetLane != 1 && bSideClear[1] && FrontGap[1] > 30.0 && ClosingSpeed[1] <= 3.0)
    {
        PerfTargetLane = 1;
    }
    else if (bReachedTarget && FrontGap[PerfTargetLane] < 25.0 && ClosingSpeed[PerfTargetLane] > 9.0)
    {
        const int32 FromLane = PerfTargetLane;
        double BestGap = 55.0;
        for (int32 Lane = 0; Lane < UE_ARRAY_COUNT(LaneOffsets); ++Lane)
        {
            if (FMath::Abs(Lane - FromLane) == 1 && bSideClear[Lane] && FrontGap[Lane] > BestGap)
            {
                PerfTargetLane = Lane;
                BestGap = FrontGap[Lane];
            }
        }
    }

    const double TargetLateral = LaneOffsets[PerfTargetLane];
    const double AimDistanceM = FMath::Max(10.0, SpeedMps * 1.20);
    const double TrackYaw = SampleEndlessAnalytical(StationM + SpeedMps * 0.36, 0.0).YawDeg;
    const double Correction = FMath::RadiansToDegrees(FMath::Atan2(TargetLateral - PredictedLateral, AimDistanceM));
    const double DesiredYaw = TrackYaw + FMath::Clamp(Correction, -18.0, 18.0);
    const double YawErr = FMath::FindDeltaAngleDegrees(SimTargetQuat.Rotator().Yaw, DesiredYaw);

    bool bBrake = false;
    for (int32 Lane = 0; Lane < UE_ARRAY_COUNT(LaneOffsets); ++Lane)
    {
        if (Lane == PerfTargetLane || FMath::Abs(PlayerLateral - LaneOffsets[Lane]) < 1.8)
        {
            const double Closing = ClosingSpeed[Lane];
            bBrake |= Closing > 1.0 && FrontGap[Lane] < 12.0 + 1.1 * Closing + FMath::Square(Closing) / 10.0;
        }
    }
    const double SimTime = FMath::Max(0.0, LatestSimTime);
    const bool bTapThrottle = FMath::Fmod(SimTime, 0.48) < 0.44;
    const bool bThrottle = CarSpeedKph < 40.0 ? bTapThrottle && FMath::Abs(YawErr) < 35.0 : CarSpeedKph < 160.0;
    PerfEndlessKeysMask = bBrake ? 2 : (bThrottle ? 1 : 0);
    // Duty-cycle the digital steering keys to make small corrections without holding full lock.
    constexpr double SteerCycleSeconds = 0.14;
    const double SteerDuty = FMath::Min(FMath::Abs(YawErr) / 9.0, 1.0);
    if (FMath::Fmod(SimTime, SteerCycleSeconds) < SteerCycleSeconds * SteerDuty)
    {
        PerfEndlessKeysMask |= YawErr > 0.0 ? 8 : 4;
    }
}

void ACareerBridgeGameMode::TickPerfBench()
{
    if (!bPerfStartedRun || RacePhaseCode != 2)
    {
        return;
    }

    const double NowSec = FPlatformTime::Seconds();
    if (PerfDriveStartSec < 0.0)
    {
        PerfDriveStartSec = NowSec;
    }

    if (bPerfEndless)
    {
        UpdatePerfEndlessDriving();
    }

    const int32 TileCrossings = PerfTileCrossingsThisTick;
    const int32 TrafficRecycles = PerfTrafficRecyclesThisTick;
    PerfTileCrossingsThisTick = 0;
    PerfTrafficRecyclesThisTick = 0;
    const double DriveSeconds = NowSec - PerfDriveStartSec;
    const double SampleSeconds = bPerfEndless ? 22.0 : 10.0;
    const FViewport* Viewport = GEngine && GEngine->GameViewport ? GEngine->GameViewport->Viewport : nullptr;
    const FIntPoint ViewportSize = Viewport ? Viewport->GetSizeXY() : FIntPoint::ZeroValue;
#if !UE_BUILD_SHIPPING
    if (bPerfProfileGpuPending && DriveSeconds >= 4.0 && Viewport)
    {
        bPerfProfileGpuPending = false;
        IConsoleManager& Console = IConsoleManager::Get();
        Console.ProcessUserConsoleInput(TEXT("r.ProfileGPU.ShowUI 0"), *GLog, GetWorld());
        Console.ProcessUserConsoleInput(TEXT("r.ProfileGPU.ThresholdPercent 0"), *GLog, GetWorld());
        Console.ProcessUserConsoleInput(TEXT("r.ProfileGPU.ShowLeafEvents 1"), *GLog, GetWorld());
        UE_LOG(LogTemp, Display, TEXT("PerfProfileGpu drive_s=%.2f speed_kph=%.2f viewport=%dx%d quality=%d screen_pct=%d"),
            DriveSeconds, CarSpeedKph, ViewportSize.X, ViewportSize.Y, QualityPresetIdx, PerfScreenPct);
        Console.ProcessUserConsoleInput(TEXT("ProfileGPU"), *GLog, GetWorld());
    }
#endif

    if (PerfSampleStartSec < 0.0)
    {
        PerfWarmupTrafficRecycles += TrafficRecycles;
        // Start the 22 s sample far enough along to reach the first tile while following traffic.
        const bool bWarmedUp = bPerfEndless ? (CarProgressM >= 520.0 || DriveSeconds >= 22.0) : DriveSeconds >= 1.5;
        if (bWarmedUp)
        {
            PerfSampleStartSec = PerfLastTickSec = NowSec;
            PerfStartViewportSize = ViewportSize;
            PerfStartProgressM = CarProgressM;
            PerfStartSpeedKph = CarSpeedKph;
            PerfStartSimTime = LatestSimTime;
            PerfStartSimCpuSeconds = ReadSimCpuSeconds(SimProcessHandle);
            PerfStartCell = CurrentBaseCell;
            PerfWarmupTrafficSpawns = PerfTrafficSpawns;
        }
        return;
    }

    const double BenchElapsed = NowSec - PerfSampleStartSec;
    if (BenchElapsed < SampleSeconds)
    {
        // The interval just ended contains the tile and traffic work from the preceding Tick.
        FPerfFrameSample& Sample = PerfSamples.AddDefaulted_GetRef();
        Sample.FrameNumber = PerfSamples.Num();
        Sample.BenchElapsed = BenchElapsed;
        Sample.FrameMs = (NowSec - PerfLastTickSec) * 1000.0;
#if IS_MONOLITHIC
        Sample.GameThreadMs = FPlatformTime::ToMilliseconds(GGameThreadTime);
        Sample.RenderThreadMs = FPlatformTime::ToMilliseconds(GRenderThreadTime);
#else
        // The installed modular editor does not export these timing counters.
        Sample.GameThreadMs = Sample.RenderThreadMs = -1.0;
#endif
        Sample.GpuMs = FPlatformTime::ToMilliseconds(RHIGetGPUFrameCycles(0));
        Sample.SpeedKph = CarSpeedKph;
        Sample.TileCrossings = TileCrossings;
        Sample.TrafficRecycles = TrafficRecycles;
        PerfLastTickSec = NowSec;
        PerfPeakTrafficCars = FMath::Max(PerfPeakTrafficCars, LatestTrafficStates.Num());
        if (ViewportSize != PerfStartViewportSize ||
            (PerfRequestedSize.X > 0 && PerfRequestedSize.Y > 0 && ViewportSize != PerfRequestedSize))
        {
            ++PerfViewportMismatchFrames;
        }
    }
    else if (!bPerfSampleFinished)
    {
        bPerfSampleFinished = true;
        const double SimCpuSeconds = ReadSimCpuSeconds(SimProcessHandle);
        if (PerfStartSimCpuSeconds >= 0.0 && SimCpuSeconds >= PerfStartSimCpuSeconds)
        {
            PerfSimCpuCorePercent = 100.0 * (SimCpuSeconds - PerfStartSimCpuSeconds) / BenchElapsed;
        }
        if (PerfStartSimTime >= 0.0 && LatestSimTime >= PerfStartSimTime)
        {
            PerfSimStepHz = 120.0 * (LatestSimTime - PerfStartSimTime) / BenchElapsed;
        }
    }
    if (!bPerfShotTaken && BenchElapsed >= SampleSeconds + 0.1)
    {
        bPerfShotTaken = true;
        const FString Img = FString::Printf(TEXT("PerfBench-%s.png"), *PerfTag);
        FScreenshotRequest::RequestScreenshot(FPaths::ProjectSavedDir() / Img, true, false);
    }
    if (BenchElapsed >= SampleSeconds + 1.5)
    {
        WritePerfBenchReport();
        bPerfBench = false;
        RequestQuitGame();
    }
}

void ACareerBridgeGameMode::WritePerfBenchReport()
{
    const int32 NumFrames = PerfSamples.Num();
    const int32 Denom = FMath::Max(1, NumFrames);
    auto Percentile = [](const TArray<double>& Sorted, double Fraction)
    {
        return Sorted.IsEmpty() ? 0.0 : Sorted[int32(Fraction * (Sorted.Num() - 1))];
    };
    auto TimingLine = [this, Denom, &Percentile](const TCHAR* Name, double FPerfFrameSample::* Field, bool bShowMedian)
    {
        TArray<double> Sorted;
        Sorted.Reserve(PerfSamples.Num());
        double Sum = 0.0;
        for (const FPerfFrameSample& Sample : PerfSamples)
        {
            const double Value = Sample.*Field;
            Sorted.Add(Value);
            Sum += Value;
        }
        Sorted.Sort();
        const FString Median = bShowMedian ? FString::Printf(TEXT(" p50=%.2f"), Percentile(Sorted, 0.50)) : FString();
        return FString::Printf(TEXT("%s mean=%.2f%s p95=%.2f max=%.2f\n"),
            Name, Sum / Denom, *Median, Percentile(Sorted, 0.95), Percentile(Sorted, 1.0));
    };

    int32 Over16 = 0;
    int32 Over33 = 0;
    int32 TileCrossings = 0;
    int32 TrafficRecycles = 0;
    FString CrossingFrames;
    double SumFrameMs = 0.0;
    for (const FPerfFrameSample& Sample : PerfSamples)
    {
        SumFrameMs += Sample.FrameMs;
        Over16 += Sample.FrameMs > 16.67;
        Over33 += Sample.FrameMs > 33.33;
        TileCrossings += Sample.TileCrossings;
        TrafficRecycles += Sample.TrafficRecycles;
        if (Sample.TileCrossings > 0)
        {
            CrossingFrames += FString::Printf(
                TEXT("frame=%d bench_elapsed_s=%.3f frame_ms=%.2f game_ms=%.2f render_ms=%.2f gpu_ms=%.2f speed_kph=%.1f tile_cross=%d\n"),
                Sample.FrameNumber, Sample.BenchElapsed, Sample.FrameMs, Sample.GameThreadMs,
                Sample.RenderThreadMs, Sample.GpuMs, Sample.SpeedKph, Sample.TileCrossings);
        }
    }
    const double SampleElapsed = PerfSamples.IsEmpty() ? 0.0 : PerfSamples.Last().BenchElapsed;
    PerfSamples.Sort([](const FPerfFrameSample& A, const FPerfFrameSample& B) { return A.FrameMs < B.FrameMs; });
    auto FramePercentile = [this, NumFrames](double Fraction)
    {
        return NumFrames == 0 ? 0.0 : PerfSamples[int32(Fraction * (NumFrames - 1))].FrameMs;
    };

    const UGameViewportClient* GameViewport = GEngine ? GEngine->GameViewport : nullptr;
    const FViewport* Viewport = GameViewport ? GameViewport->Viewport : nullptr;
    const TSharedPtr<SWindow> Window = GameViewport ? GameViewport->GetWindow() : nullptr;
    const FIntPoint ViewportSize = Viewport ? Viewport->GetSizeXY() : FIntPoint::ZeroValue;
    const int32 FullscreenMode = Window.IsValid() ? static_cast<int32>(Window->GetWindowMode()) : -1;
    const IConsoleVariable* ScreenPercentage = IConsoleManager::Get().FindConsoleVariable(TEXT("r.ScreenPercentage"));
    const UGameUserSettings* Settings = GEngine ? GEngine->GetGameUserSettings() : nullptr;
    const FCoastSplinePoint DriveOrigin = bPerfEndless
        ? SampleEndlessAnalytical(DefaultStartStationM(), 0.0) : SampleSpline(DefaultStartStationM(), 0.0);
    const FVector GlobalCarPosCm = CarPosCm + FVector(CellShiftCm, 0.0, 0.0);

    FString Report = FString::Printf(TEXT("TAG=%s FRAMES=%d AVG_FPS=%.1f\n"),
        *PerfTag, NumFrames, SumFrameMs > 0.01 ? (1000.0 * NumFrames / SumFrameMs) : 0.0);
    Report += FString::Printf(
        TEXT("VIEWPORT=%dx%d requested=%dx%d start=%dx%d mismatch_frames=%d r.ScreenPercentage=%.2f FullscreenMode=%d QualityPresetIdx=%d FPSLimit=%.1f VSync=%d DynamicResolution=%d\n"),
        ViewportSize.X, ViewportSize.Y, PerfRequestedSize.X, PerfRequestedSize.Y,
        PerfStartViewportSize.X, PerfStartViewportSize.Y, PerfViewportMismatchFrames,
        ScreenPercentage ? ScreenPercentage->GetFloat() : -1.0f, FullscreenMode, QualityPresetIdx,
        Settings ? Settings->GetFrameRateLimit() : 0.0f, Settings && Settings->IsVSyncEnabled(), Settings && Settings->IsDynamicResolutionEnabled());
    auto ReadCVar = [](const TCHAR* Name)
    {
        const IConsoleVariable* Var = IConsoleManager::Get().FindConsoleVariable(Name);
        return Var ? Var->GetInt() : -1;
    };
    Report += FString::Printf(
        TEXT("RENDER_CVARS lumen=%d ssao_levels=%d mdf=%d ssr=%d ssr_halfres=%d cascades=%d pool_mb=%d fully_load_textures=%d rdg_async=%d tsr_async=%d rhi_dedicated=%d driver_pso_cache=%d\n"),
        ReadCVar(TEXT("r.Lumen.DiffuseIndirect.Allow")), ReadCVar(TEXT("r.AmbientOcclusionLevels")),
        ReadCVar(TEXT("r.GenerateMeshDistanceFields")), ReadCVar(TEXT("r.SSR.Quality")),
        ReadCVar(TEXT("r.SSR.HalfResSceneColor")), ReadCVar(TEXT("r.Shadow.CSM.MaxCascades")),
        ReadCVar(TEXT("r.Streaming.PoolSize")), ReadCVar(TEXT("r.Streaming.FullyLoadUsedTextures")),
        ReadCVar(TEXT("r.RDG.AsyncCompute")), ReadCVar(TEXT("r.TSR.AsyncCompute")),
        IsRunningRHIInDedicatedThread(), ReadCVar(TEXT("D3D12.PSO.DriverOptimizedDiskCache")));
    Report += FString::Printf(TEXT("DISPLAY dpi_scale=%.2f secondary_screen_percentage=%d\n"),
        Window ? Window->GetDPIScaleFactor() : 1.0f, ReadCVar(TEXT("r.SecondaryScreenPercentage.GameViewport")));
    Report += FString::Printf(
        TEXT("TSR history_r11g11b10=%d history_samples=%d history_pct=%d flickering=%d resurrection=%d reprojection_field=%d hzb_occlusion=%d\n"),
        ReadCVar(TEXT("r.TSR.History.R11G11B10")), ReadCVar(TEXT("r.TSR.History.SampleCount")),
        ReadCVar(TEXT("r.TSR.History.ScreenPercentage")), ReadCVar(TEXT("r.TSR.ShadingRejection.Flickering")),
        ReadCVar(TEXT("r.TSR.Resurrection")), ReadCVar(TEXT("r.TSR.ReprojectionField")), ReadCVar(TEXT("r.HZBOcclusion")));
    Report += FString::Printf(
        TEXT("SCENARIO level=%s map_id=%s run_mode=%s redirected=%s perf_endless=%d url_perfbench=%d url_perfendless=%d url_perftag=%d\n"),
        *CurrentUeLevelShortName(), *ActiveMapId, *RunMode, *UGameplayStatics::ParseOption(OptionsString, TEXT("Redirected")), bPerfEndless,
        UGameplayStatics::HasOption(OptionsString, TEXT("PerfBench")), UGameplayStatics::HasOption(OptionsString, TEXT("PerfEndless")),
        UGameplayStatics::HasOption(OptionsString, TEXT("PerfTag")));
    Report += FString::Printf(
        TEXT("SAMPLE window_s=%.1f sampled_s=%.3f warmup_s=%.3f start_progress_m=%.1f start_speed_kph=%.1f target_speed_kph=%.1f\n"),
        bPerfEndless ? 22.0 : 10.0, SampleElapsed, PerfSampleStartSec - PerfDriveStartSec,
        PerfStartProgressM, PerfStartSpeedKph, bPerfEndless ? 160.0 : 85.0);
    Report += FString::Printf(
        TEXT("FRAME_MS mean=%.2f p50=%.2f p95=%.2f p99=%.2f max=%.2f over16.67=%d over33.33=%d\n"),
        SumFrameMs / Denom, FramePercentile(0.50), FramePercentile(0.95), FramePercentile(0.99), FramePercentile(1.0), Over16, Over33);
    Report += TimingLine(TEXT("GAME_THREAD_MS"), &FPerfFrameSample::GameThreadMs, false);
    Report += TimingLine(TEXT("RENDER_THREAD_MS"), &FPerfFrameSample::RenderThreadMs, false);
    Report += TimingLine(TEXT("GPU_MS"), &FPerfFrameSample::GpuMs, true);
    Report += FString::Printf(TEXT("SIM_HOST cpu_one_core_pct=%.2f step_hz=%.2f\n"), PerfSimCpuCorePercent, PerfSimStepHz);
    Report += FString::Printf(
        TEXT("DRIVE progress_m=%.1f speed_kph=%.1f render_disp_m=%.1f pose_gap_cm=%.1f ring=%d\n"),
        CarProgressM, CarSpeedKph, FVector::Dist2D(GlobalCarPosCm, DriveOrigin.PosCm) / 100.0,
        FVector::Dist(CarPosCm, SimTargetPosCm), PoseRing.Num());
    Report += FString::Printf(
        TEXT("EVENTS tile_crossings=%d first_cell=%lld final_cell=%lld tile_advance_m=%.3f traffic_density=%s traffic_peak=%d traffic_spawns=%d traffic_spawns_warmup=%d traffic_recycles=%d traffic_recycles_warmup=%d collisions=%d\n"),
        TileCrossings, static_cast<long long>(PerfStartCell), static_cast<long long>(CurrentBaseCell), TileAdvanceM,
        *TrafficDensity, PerfPeakTrafficCars, PerfTrafficSpawns - PerfWarmupTrafficSpawns, PerfWarmupTrafficSpawns,
        TrafficRecycles, PerfWarmupTrafficRecycles, EndlessCollisions);
    if (!CrossingFrames.IsEmpty())
    {
        Report += TEXT("TILE_CROSSING_FRAMES\n");
        Report += CrossingFrames;
    }
    Report += TEXT("TOP_SPIKES\n");
    for (int32 Rank = 1; Rank <= FMath::Min(8, NumFrames); ++Rank)
    {
        const FPerfFrameSample& Spike = PerfSamples[NumFrames - Rank];
        Report += FString::Printf(
            TEXT("rank=%d frame=%d bench_elapsed_s=%.3f frame_ms=%.2f game_ms=%.2f render_ms=%.2f gpu_ms=%.2f speed_kph=%.1f tile_cross=%d traffic_recycle=%d\n"),
            Rank, Spike.FrameNumber, Spike.BenchElapsed, Spike.FrameMs, Spike.GameThreadMs, Spike.RenderThreadMs,
            Spike.GpuMs, Spike.SpeedKph, Spike.TileCrossings, Spike.TrafficRecycles);
    }

    const FString OutPath = FPaths::ProjectSavedDir() / FString::Printf(TEXT("PerfBench-%s.txt"), *PerfTag);
    FFileHelper::SaveStringToFile(Report, *OutPath, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
}

void ACareerBridgeGameMode::UpdateHudHints(float DeltaSeconds)
{
    if (!bHudHintsManualOverride)
    {
        bHudHintsVisible = RacePhaseCode == 1 || RaceElapsedS < 8.0;
        if (bHudHintsVisible)
        {
            HudHintsOpacity = 1.0f;
            return;
        }
    }
    HudHintsOpacity = FMath::FInterpConstantTo(
        HudHintsOpacity, bHudHintsVisible ? 1.0f : 0.0f, DeltaSeconds, 1.0f / 1.2f);
}

void ACareerBridgeGameMode::Tick(float DeltaSeconds)
{
    Super::Tick(DeltaSeconds);
    if (bShaderPrewarmActive)
    {
        TickShaderPrewarm();
        return;
    }
    if (bPrewarmOnly)
    {
        return;
    }
    if (bRecordPsoTour)
    {
        TickPsoTour(DeltaSeconds);
        return;
    }
    if (bPerfBench)
    {
        TickPerfBench();
    }
    Elapsed += DeltaSeconds;
    ApplyWindowTitle();
    SyncCurrentGraphicsFromEngine();

    // 窗口失焦或最小化时自动限帧至 20 FPS，显著降低后台 GPU/CPU 占用与发热（实测与截图模式自动豁免）
    if (!bPerfBench && UiShotScreen.IsEmpty() && DriveShotSeconds <= 0.0 && ShotStation < 0.0 && !bPrewarmOnly)
    {
        bool bWindowMinimized = false;
        if (GEngine && GEngine->GameViewport)
        {
            if (TSharedPtr<SWindow> Win = GEngine->GameViewport->GetWindow(); Win.IsValid())
            {
                bWindowMinimized = Win->IsWindowMinimized();
            }
        }
        const bool bSlateActive = !FSlateApplication::IsInitialized() || FSlateApplication::Get().IsActive();
        const bool bWantBgThrottle = !bSlateActive || bWindowMinimized;
        if (bWantBgThrottle != bBackgroundThrottled)
        {
            bBackgroundThrottled = bWantBgThrottle;
            SetCoastalCVar(TEXT("t.MaxFPS"), bBackgroundThrottled ? 20.0f : CachedUserFpsLimit);
        }
    }

    const double LaunchTimeoutSec = bPendingAutoStart ? 10.0 : 4.0;
    if (bLaunchingRun && !bLevelTransitioning && (FPlatformTime::Seconds() - LaunchRequestTime) > LaunchTimeoutSec)
    {
        bLaunchingRun = false;
        bPendingAutoStart = false;
        ++StateRevision;
    }

    if (bPaintDirty && CarPaintMIDs.Num() > 0)
    {
        for (UMaterialInstanceDynamic* Mid : CarPaintMIDs)
        {
            if (Mid)
            {
                Mid->SetVectorParameterValue(TEXT("PaintColor"), CurrentPaintColor);
            }
        }
        bPaintDirty = false;
    }

    if (ShotStation >= 0.0)
    {
        FCoastSplinePoint Pt = bEndlessTilesActive
            ? SampleEndlessAnalytical(ShotStation, 0.0)
            : SampleSpline(ShotStation, 0.0);
        if (bEndlessTilesActive && TileAdvanceM > 1.0)
        {
            const int64 NewCell = FMath::FloorToInt64((Pt.PosCm.X / 100.0) / TileAdvanceM);
            UpdateEndlessTileWindow(NewCell, false);
            Pt.PosCm.X -= CellShiftCm;
        }
        CarPosCm = Pt.PosCm;
        CarRot = FRotator(0.0, Pt.YawDeg, 0.0);
        CarRenderQuat = CarRot.Quaternion();
        CarProgressM = (RunMode == TEXT("career")) ? FMath::Max(0.0, ShotStation - CareerStartProgressM) : ShotStation;
        if (RunMode == TEXT("career") && EventKind == TEXT("parking"))
        {
            CareerParkingSignedErrM = CarProgressM - GoalDistanceM;
        }
        RacePhaseCode = 2;
        if (PlayerCar)
        {
            PlayerCar->SetActorLocationAndRotation(CarPosCm, CarRot, false, nullptr,
                bPendingCameraCutThisFrame ? ETeleportType::TeleportPhysics : ETeleportType::None);
        }
        UpdateCockpitVisuals(DeltaSeconds);
        UpdatePlayerLamps(false);
        UpdateCamera(DeltaSeconds);
        ApplyPendingCameraCut();
        UpdateCareerMarkers();
        UpdateAtmosphereRuntimeFx(DeltaSeconds, false);
        if (Elapsed >= 6.5)
        {
            const FString File = FString::Printf(TEXT("CareerUE-%s-%03d.png"), *ShotTag, int32(ShotStation));
            FScreenshotRequest::RequestScreenshot(FPaths::ProjectSavedDir() / File, bShowHudInShot, false);
            SetActorTickEnabled(false);
            FTimerHandle ExitTimer;
            GetWorldTimerManager().SetTimer(ExitTimer, [] { FPlatformMisc::RequestExit(false); }, 1.8f, false);
        }
        return;
    }

    int32 KeysMask = 0;
    int32 ActionFlag = 0;
    double AnalogThrottle = 0.0;
    double AnalogBrake = 0.0;
    double AnalogSteer = 0.0;
    bool bUseAnalogPacket = false;
    bRearViewHeld = false;
    if (APlayerController* PC = GetWorld()->GetFirstPlayerController())
    {
        const bool bEscPressed = PC->WasInputKeyJustPressed(EKeys::Escape)
            || PC->WasInputKeyJustPressed(EKeys::Gamepad_Special_Right);
        if (bEscPressed)
        {
            if (RacePhaseCode == 0 && CurrentScreen != EAtelierScreen::Home)
            {
                NavigateBack();
            }
            else if (RacePhaseCode == 3 && bSettingsFromPause)
            {
                NavigateBack();
            }
            else if (RacePhaseCode == 4)
            {
                if (bAiTrainingTrial || bAiDemoRecording)
                {
                    CurrentScreen = EAtelierScreen::AiTraining;
                }
                else if (RunMode == TEXT("distance_challenge") || RunMode == TEXT("endless"))
                {
                    CurrentScreen = EAtelierScreen::EndlessHighway;
                }
                else if (RunMode == TEXT("time_trial") || RunMode == TEXT("free_drive"))
                {
                    CurrentScreen = EAtelierScreen::MapSelect;
                }
                else
                {
                    SyncBoardChapterToSelectedEvent();
                    CurrentScreen = EAtelierScreen::CareerBoard;
                }
                SendSimpleCommand(TEXT("menu"));
            }
            else if (bLiveGameHost || RacePhaseCode == 1 || RacePhaseCode == 2 || RacePhaseCode == 3)
            {
                ActionFlag = 1;
            }
        }
        const bool bCamToggle = PC->WasInputKeyJustPressed(EKeys::C)
            || PC->WasInputKeyJustPressed(EKeys::Gamepad_FaceButton_Top);
        if (bCamToggle && (RacePhaseCode == 1 || RacePhaseCode == 2))
        {
            CycleCameraMode(1);
            SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"camera\"}"));
            CameraToastExpireTime = Elapsed + 2.2;
            HudToastText = FString::Printf(TEXT("视角已切换 · %s"), *GetCameraModeLabel());
            HudToastExpireTime = Elapsed + 2.2;
        }
        const bool bShiftDown = PC->IsInputKeyDown(EKeys::LeftShift) || PC->IsInputKeyDown(EKeys::RightShift);
        const bool bCareerRestart = (RunMode == TEXT("career"));
        if (PC->WasInputKeyJustPressed(EKeys::R) && RacePhaseCode != 0 && !(RacePhaseCode == 3 && bSettingsFromPause))
        {
            ActionFlag = (RacePhaseCode == 2 && !bShiftDown && !bCareerRestart) ? 3 : 2;
        }
        if (PC->WasInputKeyJustPressed(EKeys::Gamepad_FaceButton_Right) && RacePhaseCode == 2)
        {
            ActionFlag = bCareerRestart ? 2 : 3;
        }
        if (RacePhaseCode == 1 || RacePhaseCode == 2)
        {
            if (PC->WasInputKeyJustPressed(EKeys::H))
            {
                bHudHintsManualOverride = true;
                bHudHintsVisible = !bHudHintsVisible;
            }
            // AI 群车演化 / 赛道实时带教 / 6 车锦标赛快捷键
            if (RacePhaseCode == 2 && (bAiTrainingTrial || AiArenaMode == TEXT("live_evo") || AiArenaMode == TEXT("grand_prix")))
            {
                if (PC->WasInputKeyJustPressed(EKeys::One)) ActionFlag = 10;
                else if (PC->WasInputKeyJustPressed(EKeys::Two)) ActionFlag = 11;
                else if (PC->WasInputKeyJustPressed(EKeys::Three)) ActionFlag = 12;
                else if (PC->WasInputKeyJustPressed(EKeys::Four)) ActionFlag = 13;
                else if (PC->WasInputKeyJustPressed(EKeys::G)) ActionFlag = 14;
                else if (PC->WasInputKeyJustPressed(EKeys::B)) ActionFlag = 15;
                else if (PC->WasInputKeyJustPressed(EKeys::F)) ActionFlag = 16;
                else if (PC->WasInputKeyJustPressed(EKeys::SpaceBar))
                {
                    ActionFlag = bAiTrainingTrial ? 18 : 16;
                }
                else if (PC->WasInputKeyJustPressed(EKeys::Tab)) ActionFlag = 17;
            }
            bRearViewHeld = RacePhaseCode == 2
                && (PC->IsInputKeyDown(EKeys::V) || PC->IsInputKeyDown(EKeys::Gamepad_LeftShoulder));
            if (PC->IsInputKeyDown(EKeys::W) || PC->IsInputKeyDown(EKeys::Up)) KeysMask |= 1;
            if (PC->IsInputKeyDown(EKeys::S) || PC->IsInputKeyDown(EKeys::Down)) KeysMask |= 2;
            if (PC->IsInputKeyDown(EKeys::A) || PC->IsInputKeyDown(EKeys::Left)) KeysMask |= 4;
            if (PC->IsInputKeyDown(EKeys::D) || PC->IsInputKeyDown(EKeys::Right)) KeysMask |= 8;
            if (PC->WasInputKeyJustPressed(EKeys::Q) || PC->WasInputKeyJustPressed(EKeys::Gamepad_DPad_Down)) KeysMask |= 16;
            if (PC->WasInputKeyJustPressed(EKeys::E) || PC->WasInputKeyJustPressed(EKeys::Gamepad_DPad_Up)) KeysMask |= 32;

            const double RawSteer = double(PC->GetInputAnalogKeyState(EKeys::Gamepad_LeftX));
            const double RawThrottle = double(PC->GetInputAnalogKeyState(EKeys::Gamepad_RightTriggerAxis));
            const double RawBrake = double(PC->GetInputAnalogKeyState(EKeys::Gamepad_LeftTriggerAxis));
            const double Dz = FMath::Clamp(GamepadDeadzone, 0.0, 0.30);
            const double AbsSteer = FMath::Abs(RawSteer);
            if (AbsSteer > Dz && Dz < 0.99)
            {
                const double Norm = FMath::Clamp((AbsSteer - Dz) / (1.0 - Dz), 0.0, 1.0);
                AnalogSteer = (RawSteer >= 0.0 ? 1.0 : -1.0) * FMath::Pow(Norm, FMath::Clamp(GamepadSteerExponent, 1.0, 2.5));
            }
            AnalogThrottle = RawThrottle > 0.04 ? FMath::Clamp((RawThrottle - 0.04) / 0.96, 0.0, 1.0) : 0.0;
            AnalogBrake = RawBrake > 0.04 ? FMath::Clamp((RawBrake - 0.04) / 0.96, 0.0, 1.0) : 0.0;

            const bool bKeyboardDriving = (KeysMask & 15) != 0;
            const bool bGamepadInputNow = (FMath::Abs(AnalogSteer) > 0.0) || (AnalogThrottle > 0.0) || (AnalogBrake > 0.0);
            if (bKeyboardDriving)
            {
                bGamepadActive = false;
            }
            else if (bGamepadInputNow)
            {
                bGamepadActive = true;
            }
            bUseAnalogPacket = bGamepadActive && !bKeyboardDriving;
        }
        else
        {
            bGamepadActive = false;
            HandleMenuKeyboard(PC);
            if (RacePhaseCode == 0 && CurrentScreen == EAtelierScreen::Garage)
            {
                const double OrbitDt = FMath::Clamp(double(DeltaSeconds), 0.0005, 0.05);
                const bool bHoldLeft = PC->IsInputKeyDown(EKeys::Left) || PC->IsInputKeyDown(EKeys::A) || (GarageHoldOrbitDir < 0);
                const bool bHoldRight = PC->IsInputKeyDown(EKeys::Right) || PC->IsInputKeyDown(EKeys::D) || (GarageHoldOrbitDir > 0);
                if (bHoldLeft) ManualOrbitDeg -= 72.0 * OrbitDt;
                if (bHoldRight) ManualOrbitDeg += 72.0 * OrbitDt;
                if (PC->IsInputKeyDown(EKeys::Up) || PC->IsInputKeyDown(EKeys::W))
                {
                    GaragePitchDeg = FMath::Clamp(GaragePitchDeg + 26.0 * OrbitDt, 6.0, 34.0);
                }
                if (PC->IsInputKeyDown(EKeys::Down) || PC->IsInputKeyDown(EKeys::S))
                {
                    GaragePitchDeg = FMath::Clamp(GaragePitchDeg - 26.0 * OrbitDt, 6.0, 34.0);
                }
            }
            else
            {
                GarageHoldOrbitDir = 0;
            }
        }
        bool bTextFocused = false;
        if (FSlateApplication::IsInitialized())
        {
            if (TSharedPtr<SWidget> Focused = FSlateApplication::Get().GetKeyboardFocusedWidget(); Focused.IsValid())
            {
                bTextFocused = Focused->GetTypeAsString().Contains(TEXT("EditableText"));
            }
        }
        if (!bTextFocused)
        {
            if (PC->WasInputKeyJustPressed(EKeys::N) || PC->WasInputKeyJustPressed(EKeys::Gamepad_DPad_Right)) KeysMask |= 64;
            if (PC->WasInputKeyJustPressed(EKeys::M) || PC->WasInputKeyJustPressed(EKeys::Gamepad_DPad_Left)) KeysMask |= 128;
            const bool bAiArenaKeys = (RacePhaseCode == 2)
                && (bAiTrainingTrial || AiArenaMode == TEXT("live_evo") || AiArenaMode == TEXT("grand_prix"));
            if ((PC->WasInputKeyJustPressed(EKeys::B) && !bAiArenaKeys) || PC->WasInputKeyJustPressed(EKeys::RightBracket))
            {
                SendJsonCommand(TEXT("{\"op\":\"next_track\",\"step\":1}"));
            }
            if ((PC->WasInputKeyJustPressed(EKeys::J) || PC->WasInputKeyJustPressed(EKeys::Gamepad_LeftThumbstick))
                && (RacePhaseCode == 1 || RacePhaseCode == 2))
            {
                SendSimpleCommand(TEXT("horn"));
            }
            if (PC->WasInputKeyJustPressed(EKeys::K) && IsDynamicWeatherActive())
            {
                if (PC->IsInputKeyDown(EKeys::LeftShift) || PC->IsInputKeyDown(EKeys::RightShift))
                {
                    ToggleDynamicWeatherLock();
                }
                else
                {
                    CycleDynamicWeatherChapter();
                }
            }
            if (PC->WasInputKeyJustPressed(EKeys::L) && (RacePhaseCode == 1 || RacePhaseCode == 2))
            {
                CycleHeadlightMode();
            }
        }
        if (bBridgeConnected && RequestedWeatherChapter >= 0 && !bAppliedRequestedWeather)
        {
            bAppliedRequestedWeather = true;
            SendJsonCommand(FString::Printf(
                TEXT("{\"op\":\"set_weather_chapter\",\"chapter\":%d,\"instant\":true,\"locked\":true,\"trigger_lightning\":%s}"),
                RequestedWeatherChapter,
                bRequestedWeatherLightning ? TEXT("true") : TEXT("false")));
        }
        if (bBridgeConnected)
        {
            FString DesiredMusicCtx = TEXT("home");
            if (CurrentScreen == EAtelierScreen::Garage) DesiredMusicCtx = TEXT("garage");
            else if (CurrentScreen == EAtelierScreen::AiTraining) DesiredMusicCtx = TEXT("ai_training");
            else if (CurrentScreen == EAtelierScreen::CareerBrief) DesiredMusicCtx = TEXT("briefing");
            if (DesiredMusicCtx != LastSyncedMusicContext)
            {
                LastSyncedMusicContext = DesiredMusicCtx;
                SendJsonCommand(FString::Printf(TEXT("{\"op\":\"set_music_context\",\"context\":\"%s\"}"), *DesiredMusicCtx));
            }
        }
        if (PC->WasInputKeyJustPressed(EKeys::F9) && (RacePhaseCode == 1 || RacePhaseCode == 2 || RacePhaseCode == 3))
        {
            SendSimpleCommand(TEXT("toggle_telemetry"));
        }
        if ((PC->WasInputKeyJustPressed(EKeys::T) || PC->WasInputKeyJustPressed(EKeys::Gamepad_FaceButton_Left))
            && (RacePhaseCode == 1 || RacePhaseCode == 2))
        {
            SendSimpleCommand(TEXT("toggle_ai"));
        }
        if (PC->WasInputKeyJustPressed(EKeys::Y) && (RacePhaseCode == 1 || RacePhaseCode == 2))
        {
            SendSimpleCommand(TEXT("toggle_ai_xray"));
        }
    }

    if (bPerfBench && bBridgeConnected)
    {
        if (!bPerfStartedRun && Elapsed >= 2.0)
        {
            bPerfStartedRun = true;
            if (bPerfEndless)
            {
                StartEndlessHighway(LaunchMapId, TEXT("busy"), false);
            }
            else
            {
                StartRunSafe(TEXT("start_free_drive"));
            }
        }
        if (RacePhaseCode == 2)
        {
            if (bPerfEndless)
            {
                KeysMask = PerfEndlessKeysMask;
            }
            else
            {
                const FCoastSplinePoint Ahead = SampleSpline(
                    FMath::Clamp(CarProgressM + 22.0, 0.0, FMath::Max(100.0, GoalDistanceM - 5.0)), 0.0);
                const FVector ToAhead = (Ahead.PosCm - CarPosCm).GetSafeNormal2D();
                const double DesiredYaw = FMath::RadiansToDegrees(FMath::Atan2(ToAhead.Y, ToAhead.X));
                const double YawErr = FMath::FindDeltaAngleDegrees(CarRot.Yaw, DesiredYaw);
                KeysMask = CarSpeedKph < 85.0 ? 1 : 0;
                if (YawErr > 3.5) KeysMask |= 8;
                else if (YawErr < -3.5) KeysMask |= 4;
            }
        }
    }

    // 实机取证时使用同一个输入通道，灯光仍由宿主回传的遥测驱动。
    double DriveShotElapsed = -1.0;
    const bool bShotPauseMode = FParse::Param(FCommandLine::Get(), TEXT("ShotPause"));
    if (DriveShotSeconds > 0.0 && bBridgeConnected && (RacePhaseCode == 2 || (bShotPauseMode && RacePhaseCode == 3)))
    {
        if (DriveShotStartSec < 0.0)
        {
            DriveShotStartSec = FPlatformTime::Seconds();
        }
        if (RacePhaseCode == 2)
        {
            if (bEndlessTilesActive)
            {
                FCoastSplinePoint Ahead = SampleEndlessAnalytical(CarProgressM + 26.0, 0.0);
                Ahead.PosCm.X -= CellShiftCm;
                const FVector ToAhead = (Ahead.PosCm - CarPosCm).GetSafeNormal2D();
                const double DesiredYaw = FMath::RadiansToDegrees(FMath::Atan2(ToAhead.Y, ToAhead.X));
                const double YawErr = FMath::FindDeltaAngleDegrees(CarRot.Yaw, DesiredYaw);
                const double TargetKph = (DriveShotTargetKph > 10.0) ? DriveShotTargetKph : 105.0;
                KeysMask = (CarSpeedKph < TargetKph) ? 1 : 0;
                if (YawErr > 2.5) KeysMask |= 8;
                else if (YawErr < -2.5) KeysMask |= 4;
            }
            else
            {
                const double TargetKph = (DriveShotTargetKph > 10.0) ? DriveShotTargetKph : 85.0;
                KeysMask = (CarSpeedKph < TargetKph) ? 1 : 0;
                const FVector Ahead = SampleSpline(DefaultStartStationM() + CarProgressM + 22.0, 0.0).PosCm;
                const double YawErr = FMath::FindDeltaAngleDegrees(CarRot.Yaw, (Ahead - CarPosCm).Rotation().Yaw);
                if (YawErr > 3.5) KeysMask |= 8;
                else if (YawErr < -3.5) KeysMask |= 4;
            }
        }
        else
        {
            KeysMask = 0;
        }
        DriveShotElapsed = FPlatformTime::Seconds() - DriveShotStartSec;
        if (RacePhaseCode == 2 && DriveShotBrakeSeconds > 0.0 && DriveShotElapsed >= DriveShotSeconds - DriveShotBrakeSeconds)
        {
            KeysMask = (KeysMask & ~1) | 2;
        }
    }

    if (bBridgeConnected || bLiveGameHost)
    {
        if (bUseAnalogPacket && !bPerfBench && DriveShotElapsed < 0.0)
        {
            SendAnalogControlPacket(AnalogThrottle, AnalogBrake, AnalogSteer, ActionFlag, KeysMask);
        }
        else
        {
            SendControlPacket(KeysMask, ActionFlag);
        }
    }
    PollHostPackets();
    UpdateHudHints(DeltaSeconds);
    UpdateSmoothedCarPose(DeltaSeconds);
    UpdateInputMode();

    if (PlayerCar)
    {
        PlayerCar->SetActorLocationAndRotation(CarPosCm, CarRot, false, nullptr,
            bPendingCameraCutThisFrame ? ETeleportType::TeleportPhysics : ETeleportType::None);
    }
    UpdateWheelVisuals(DeltaSeconds);
    UpdateCockpitVisuals(DeltaSeconds);
    UpdateTrafficVisuals(DeltaSeconds);
    UpdateGhostVisual(DeltaSeconds);
    UpdateCamera(DeltaSeconds);
    ApplyPendingCameraCut();
    UpdateCareerMarkers();
    UpdateAiFleetVisuals(DeltaSeconds);
    UpdateAdsDebugVisuals();
    TickOfflineCameraCapture(DeltaSeconds);
    const bool bBrakingNow = SimBrake > 0.08f;
    UpdatePlayerLamps(bBrakingNow);
    UpdateAtmosphereRuntimeFx(DeltaSeconds, bBrakingNow);

    if (DriveShotElapsed >= 0.0 && DriveShotElapsed >= DriveShotSeconds)
    {
        int32 VisibleBrakeCars = 0, VisibleBlinkCars = 0;
        const FVector ViewForward = (CamLookCm - CamPosCm).GetSafeNormal();
        for (const FTrafficCarActorSlot& Slot : TrafficPool)
        {
            if (!Slot.bVisible)
            {
                continue;
            }
            const FVector Offset = Slot.SmoothedWorldPosCm - FVector(CellShiftCm, 0.0, 0.0) - CamPosCm;
            const double DistSq = Offset.SizeSquared();
            if (DistSq <= FMath::Square(14000.0) && FVector::DotProduct(ViewForward, Offset) > 0.84 * FMath::Sqrt(DistSq))
            {
                VisibleBrakeCars += (Slot.Lamps.AppliedState & LampsBrake) != 0;
                VisibleBlinkCars += (Slot.Lamps.AppliedState & (LampsLeft | LampsRight)) != 0;
            }
        }

        if (FParse::Param(FCommandLine::Get(), TEXT("ShotPause")) && RacePhaseCode == 2)
        {
            SendSimpleCommand(TEXT("pause"));
            DriveShotSeconds = DriveShotElapsed + 0.35;
        }
        else if ((!bDriveShotWaitSignals || (VisibleBrakeCars && VisibleBlinkCars))
            || DriveShotElapsed >= DriveShotSeconds + 18.0)
        {
            const FString Base = FPaths::ProjectSavedDir() / FString::Printf(TEXT("CareerUE-%s-live"), *ShotTag);
            const bool bShowUiLive = !FParse::Param(FCommandLine::Get(), TEXT("NoHud"));
            FScreenshotRequest::RequestScreenshot(Base + TEXT(".png"), bShowUiLive, false);
            const FString ShotTelemetry = FString::Printf(
                TEXT("map=%s elapsed=%.2f progress_m=%.2f speed_kph=%.2f sim_brake=%.3f brake_glow=%.3f dusk_beam=%d traffic=%d brake_ahead=%d blink_ahead=%d impact=%.3f lat_g=%.3f long_g=%.3f camera=%d rear_view=%.3f gear=%d\n"),
                *ActiveMapId, DriveShotElapsed, CarProgressM, CarSpeedKph, SimBrake, SmoothedBrakeGlow,
                HeadRoadLight && HeadRoadLight->IsVisible(), LatestTrafficStates.Num(), VisibleBrakeCars,
                VisibleBlinkCars, SimImpactIntensity, SimLatG, SimLongG, CameraModeIdx, RearViewBlend, CarGear);
            const FString HudTelemetry = FString::Printf(
                TEXT("run_mode=%s unit=%s race_elapsed=%.3f road_station=%.2f finish_station=%.2f gold_target=%.2f hints_opacity=%.3f sim_throttle=%.3f rpm=%.1f\n"),
                *RunMode, bUseMph ? TEXT("mph") : TEXT("km/h"), RaceElapsedS, GetHudRoadStation(), GetHudFinishStation(),
                GoldTargetS, HudHintsOpacity, SimThrottle, CarRpm);
            FFileHelper::SaveStringToFile(ShotTelemetry + HudTelemetry, *(Base + TEXT(".txt")));
            DriveShotSeconds = -1.0;
            FTimerHandle ExitTimer;
            GetWorldTimerManager().SetTimer(ExitTimer, [] { FPlatformMisc::RequestExit(false); }, 1.5f, false);
        }
    }

    if (!UiShotScreen.IsEmpty() && Elapsed >= 4.5 && bBridgeConnected)
    {
        const FString File = (ShotTag != TEXT("view"))
            ? FString::Printf(TEXT("AtelierUI-%s-%s.png"), *UiShotScreen, *ShotTag)
            : FString::Printf(TEXT("AtelierUI-%s.png"), *UiShotScreen);
        FScreenshotRequest::RequestScreenshot(FPaths::ProjectSavedDir() / File, true, false);
        UiShotScreen.Empty();
        FTimerHandle ExitTimer;
        GetWorldTimerManager().SetTimer(ExitTimer, [] { FPlatformMisc::RequestExit(false); }, 1.5f, false);
    }
}

void ACareerBridgeGameMode::CycleDynamicWeatherChapter()
{
    if (!bBridgeConnected)
    {
        return;
    }
    WeatherSwitchPulseTime = Elapsed;
    SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
    SendJsonCommand(TEXT("{\"op\":\"cycle_weather\"}"));
}

void ACareerBridgeGameMode::ToggleDynamicWeatherLock()
{
    if (!bBridgeConnected)
    {
        return;
    }
    WeatherSwitchPulseTime = Elapsed;
    SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
    SendJsonCommand(TEXT("{\"op\":\"toggle_weather_lock\"}"));
}

void ACareerBridgeGameMode::SetDynamicWeatherMode(const FString& Mode, int32 ChapterIdx, bool bInstant)
{
    WeatherMode = Mode;
    if (ChapterIdx >= 0)
    {
        WeatherChapterPref = ChapterIdx;
    }
    WeatherSwitchPulseTime = Elapsed;
    if (!bBridgeConnected)
    {
        return;
    }
    SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
    if (ChapterIdx >= 0)
    {
        SendJsonCommand(FString::Printf(
            TEXT("{\"op\":\"set_weather_mode\",\"mode\":\"%s\",\"chapter\":%d,\"instant\":%s,\"toast\":false}"),
            *Mode, ChapterIdx, bInstant ? TEXT("true") : TEXT("false")));
    }
    else
    {
        SendJsonCommand(FString::Printf(
            TEXT("{\"op\":\"set_weather_mode\",\"mode\":\"%s\",\"instant\":%s,\"toast\":false}"),
            *Mode, bInstant ? TEXT("true") : TEXT("false")));
    }
    ++StateRevision;
}

void ACareerBridgeGameMode::ParseWeatherPacket(const FString& Payload)
{
    // WEATHER <active> <season_phase> <rain> <storm> <snow> <wind> <leaf_rate> <leaf_kind>
    //         <wetness> <sun_pitch> <sun_yaw> <sun_temp> <sun_intensity> <sun_glow>
    //         <lightning_flash> <lightning_az> <lightning_seq> <chapter_idx> <asphalt_mu> <label_utf8>
    const TCHAR* Cursor = *Payload;
    auto NextToken = [&Cursor](FString& Out) -> bool
    {
        while (*Cursor == TEXT(' ') || *Cursor == TEXT('\t'))
        {
            ++Cursor;
        }
        if (*Cursor == 0)
        {
            return false;
        }
        const TCHAR* Start = Cursor;
        while (*Cursor != 0 && *Cursor != TEXT(' ') && *Cursor != TEXT('\t'))
        {
            ++Cursor;
        }
        Out = FString(int32(Cursor - Start), Start);
        return true;
    };

    FString Tok;
    if (!NextToken(Tok))
    {
        return;
    }
    const bool bAct = FCString::Atoi(*Tok) != 0;
    WeatherState.bActive = bAct;
    if (!bAct)
    {
        WeatherState.RainIntensity = 0.0f;
        WeatherState.StormIntensity = 0.0f;
        WeatherState.SnowCoverage = 0.0f;
        WeatherState.LeafRate = 0.0f;
        WeatherState.LightningFlash = 0.0f;
        WeatherState.Label.Empty();
        return;
    }

    auto ReadFloat = [&NextToken](float& Out) -> bool
    {
        FString T;
        if (!NextToken(T)) return false;
        Out = FCString::Atof(*T);
        return true;
    };
    auto ReadInt = [&NextToken](int32& Out) -> bool
    {
        FString T;
        if (!NextToken(T)) return false;
        Out = FCString::Atoi(*T);
        return true;
    };

    ReadFloat(WeatherState.SeasonPhase);
    ReadFloat(WeatherState.RainIntensity);
    ReadFloat(WeatherState.StormIntensity);
    ReadFloat(WeatherState.SnowCoverage);
    ReadFloat(WeatherState.WindStrength);
    ReadFloat(WeatherState.LeafRate);
    ReadInt(WeatherState.LeafKind);
    ReadFloat(WeatherState.RoadWetness);
    ReadFloat(WeatherState.SunPitch);
    ReadFloat(WeatherState.SunYaw);
    ReadFloat(WeatherState.SunTemp);
    ReadFloat(WeatherState.SunIntensity);
    ReadFloat(WeatherState.SunGlow);
    ReadFloat(WeatherState.LightningFlash);
    ReadFloat(WeatherState.LightningAzimuth);
    ReadInt(WeatherState.LightningSeq);
    ReadInt(WeatherState.ChapterIndex);
    ReadFloat(WeatherState.AsphaltMu);

    // 兼容可选扩展字段 night_factor 与 locked（位于 AsphaltMu 与 UTF-8 标签之间）
    WeatherState.NightFactor = 0.0f;
    WeatherState.bLocked = false;
    auto PeekNumeric = [](const TCHAR* Ptr) -> bool
    {
        while (*Ptr == TEXT(' ') || *Ptr == TEXT('\t'))
        {
            ++Ptr;
        }
        return (*Ptr >= TEXT('0') && *Ptr <= TEXT('9')) || *Ptr == TEXT('-') || *Ptr == TEXT('.');
    };
    if (PeekNumeric(Cursor))
    {
        ReadFloat(WeatherState.NightFactor);
        if (PeekNumeric(Cursor))
        {
            int32 LockedInt = 0;
            ReadInt(LockedInt);
            WeatherState.bLocked = (LockedInt != 0);
        }
    }

    while (*Cursor == TEXT(' ') || *Cursor == TEXT('\t'))
    {
        ++Cursor;
    }
    WeatherState.Label = FString(Cursor).TrimEnd();
    if (WeatherState.bActive && LastDynamicIslandChapter >= 0 && WeatherState.ChapterIndex != LastDynamicIslandChapter)
    {
        WeatherSwitchPulseTime = Elapsed;
    }
    LastDynamicIslandChapter = WeatherState.ChapterIndex;
}

void ACareerBridgeGameMode::EnsureWeatherFxActors()
{
    if (WeatherFxRoot && WeatherLeafISM && WeatherRainISM && WeatherBoltISM)
    {
        return;
    }
    UWorld* World = GetWorld();
    if (!World)
    {
        return;
    }
    if (!FourSeasonsLeafMesh)
    {
        FourSeasonsLeafMesh = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Maps/FourSeasons/FX/SM_FS_Leaf.SM_FS_Leaf"));
    }
    if (!FourSeasonsRainMesh)
    {
        FourSeasonsRainMesh = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Maps/FourSeasons/FX/SM_FS_RainStreak.SM_FS_RainStreak"));
    }
    if (!FourSeasonsBoltMesh)
    {
        FourSeasonsBoltMesh = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Maps/FourSeasons/FX/SM_FS_LightningBolt.SM_FS_LightningBolt"));
    }
    if (!FourSeasonsSprayMesh)
    {
        FourSeasonsSprayMesh = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Maps/FourSeasons/FX/SM_FS_Spray.SM_FS_Spray"));
    }
    if (!FourSeasonsLeafMesh || !FourSeasonsRainMesh || !FourSeasonsBoltMesh)
    {
        return;
    }

    FActorSpawnParameters Params;
    Params.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
    WeatherFxRoot = World->SpawnActor<AActor>(AActor::StaticClass(), FVector::ZeroVector, FRotator::ZeroRotator, Params);
    if (!WeatherFxRoot)
    {
        return;
    }
    USceneComponent* RootComp = NewObject<USceneComponent>(WeatherFxRoot, TEXT("WeatherFxRoot"));
    RootComp->SetMobility(EComponentMobility::Movable);
    WeatherFxRoot->SetRootComponent(RootComp);
    RootComp->RegisterComponent();

    auto MakeIsm = [&](const TCHAR* Name, UStaticMesh* Mesh, int32 Count) -> UInstancedStaticMeshComponent*
    {
        UInstancedStaticMeshComponent* Comp = NewObject<UInstancedStaticMeshComponent>(WeatherFxRoot, Name);
        Comp->SetMobility(EComponentMobility::Movable);
        Comp->SetStaticMesh(Mesh);
        Comp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
        Comp->SetGenerateOverlapEvents(false);
        Comp->SetCastShadow(false);
        Comp->bAffectDynamicIndirectLighting = false;
        Comp->bAffectDistanceFieldLighting = false;
        Comp->bNeverDistanceCull = true;
        Comp->SetupAttachment(RootComp);
        Comp->RegisterComponent();
        TArray<FTransform> Init;
        Init.Reserve(Count);
        const FTransform Hidden(FRotator::ZeroRotator, FVector(0.0, 0.0, -50000.0), FVector::ZeroVector);
        for (int32 i = 0; i < Count; ++i)
        {
            Init.Add(Hidden);
        }
        Comp->AddInstances(Init, false, true);
        return Comp;
    };

    constexpr int32 LEAF_COUNT = 360;
    constexpr int32 RAIN_COUNT = 720;
    constexpr int32 BOLT_SEGS = 42;
    constexpr int32 SPRAY_COUNT = 64;

    WeatherLeafISM = MakeIsm(TEXT("WeatherLeafISM"), FourSeasonsLeafMesh, LEAF_COUNT);
    WeatherRainISM = MakeIsm(TEXT("WeatherRainISM"), FourSeasonsRainMesh, RAIN_COUNT);
    WeatherBoltISM = MakeIsm(TEXT("WeatherBoltISM"), FourSeasonsBoltMesh, BOLT_SEGS);
    if (FourSeasonsSprayMesh)
    {
        WeatherSprayISM = MakeIsm(TEXT("WeatherSprayISM"), FourSeasonsSprayMesh, SPRAY_COUNT);
    }

    FRandomStream Rng(532026);
    LeafParticles.SetNum(LEAF_COUNT);
    for (int32 i = 0; i < LEAF_COUNT; ++i)
    {
        FWeatherParticle& P = LeafParticles[i];
        P.LocalOffsetCm = FVector(
            Rng.FRandRange(-1600.0f, 5600.0f),
            Rng.FRandRange(-2400.0f, 2400.0f),
            Rng.FRandRange(30.0f, 1550.0f));
        P.Rot = FRotator(Rng.FRandRange(-180.0f, 180.0f), Rng.FRandRange(-180.0f, 180.0f), Rng.FRandRange(-180.0f, 180.0f));
        P.SpinDeg = FVector(Rng.FRandRange(-140.0f, 140.0f), Rng.FRandRange(-160.0f, 160.0f), Rng.FRandRange(-180.0f, 180.0f));
        P.Phase = Rng.FRandRange(0.0f, 6.28318f);
        P.Scale = Rng.FRandRange(0.68f, 1.42f);
    }

    RainParticles.SetNum(RAIN_COUNT);
    for (int32 i = 0; i < RAIN_COUNT; ++i)
    {
        FWeatherParticle& P = RainParticles[i];
        P.LocalOffsetCm = FVector(
            Rng.FRandRange(-900.0f, 4400.0f),
            Rng.FRandRange(-2000.0f, 2000.0f),
            Rng.FRandRange(10.0f, 1750.0f));
        P.Phase = Rng.FRandRange(0.0f, 6.28318f);
        P.Scale = Rng.FRandRange(0.75f, 1.45f);
    }

    SprayParticles.SetNum(SPRAY_COUNT);
    for (int32 i = 0; i < SPRAY_COUNT; ++i)
    {
        FWeatherParticle& P = SprayParticles[i];
        P.Phase = float(i) / float(SPRAY_COUNT);
        P.Scale = Rng.FRandRange(0.75f, 1.30f);
        P.SpinDeg = FVector(Rng.FRandRange(-22.0f, 22.0f), Rng.FRandRange(-180.0f, 180.0f), Rng.FRandRange(0.0f, 1.0f));
    }

    LeafXformScratch.SetNumUninitialized(LEAF_COUNT);
    RainXformScratch.SetNumUninitialized(RAIN_COUNT);
    BoltXformScratch.SetNumUninitialized(BOLT_SEGS);
    SprayXformScratch.SetNumUninitialized(SPRAY_COUNT);
    WeatherLeafISM->SetVisibility(false, false);
    WeatherRainISM->SetVisibility(false, false);
    WeatherBoltISM->SetVisibility(false, false);
    if (WeatherSprayISM)
    {
        WeatherSprayISM->SetVisibility(false, false);
    }
    bWeatherLeafVisible = false;
    bWeatherRainVisible = false;
    bWeatherBoltVisible = false;
    bWeatherSprayVisible = false;
}

void ACareerBridgeGameMode::RebuildLightningBoltGeometry(float AzimuthDeg, int32 SeedSeq)
{
    LightningBoltTransforms.Reset();
    const FVector Origin = ChaseCamera ? ChaseCamera->GetActorLocation() : CarPosCm;
    const FVector CamFwd = ChaseCamera ? ChaseCamera->GetActorForwardVector().GetSafeNormal2D() : FVector(1.0, 0.0, 0.0);
    const FVector CamRight(-CamFwd.Y, CamFwd.X, 0.0);

    FRandomStream Rng(SeedSeq * 7919 + 1337);
    const float AzRad = FMath::DegreesToRadians(AzimuthDeg);
    const FVector Dir = (CamFwd * FMath::Cos(AzRad) + CamRight * FMath::Sin(AzRad)).GetSafeNormal2D();
    const FVector Lat(-Dir.Y, Dir.X, 0.0);

    // 按闪光峰值联动闪电视觉远近：近雷落雷距离更近更耀眼，远雷在远山天际闪烁
    const float Nearness = FMath::Clamp((WeatherState.LightningFlash - 0.50f) / 0.48f, 0.0f, 1.0f);
    const double DistCm = FMath::Lerp(Rng.FRandRange(39000.0f, 52000.0f), Rng.FRandRange(16500.0f, 25500.0f), Nearness);
    const FVector SkyTop = Origin + Dir * DistCm + FVector(0.0, 0.0, FMath::Lerp(24500.0, 18500.0, Nearness));
    const FVector GroundEnd = Origin + Dir * (DistCm + Rng.FRandRange(-1800.0f, 1800.0f))
        + Lat * Rng.FRandRange(-3600.0f, 3600.0f) + FVector(0.0, 0.0, 1050.0);

    TArray<FVector> TrunkNodes;
    auto AppendChain = [&](const FVector& A, const FVector& B, int32 Segs, float JitterCm, float WidthScale, bool bRecordNodes)
    {
        FVector Prev = A;
        if (bRecordNodes)
        {
            TrunkNodes.Reset();
            TrunkNodes.Add(A);
        }
        for (int32 i = 1; i <= Segs; ++i)
        {
            const float T = float(i) / float(Segs);
            FVector Cur = FMath::Lerp(A, B, T);
            if (i < Segs)
            {
                const float Env = FMath::Sin(T * PI);
                const float SharpKink = ((i & 1) ? 1.0f : -1.0f) * Rng.FRandRange(0.28f, 0.65f);
                Cur += Lat * (Rng.FRandRange(-JitterCm, JitterCm) + SharpKink * JitterCm * 0.45f) * Env;
                Cur += Dir * Rng.FRandRange(-JitterCm * 0.32f, JitterCm * 0.32f) * Env;
            }
            if (bRecordNodes)
            {
                TrunkNodes.Add(Cur);
            }
            const FVector Delta = Cur - Prev;
            const double Len = Delta.Size();
            if (Len > 10.0)
            {
                const FVector Mid = (Prev + Cur) * 0.5;
                // SM_FS_LightningBolt 沿局部 +Z 延伸 100 cm（-50..+50 cm），对齐局部 Z 轴至段方向
                const FQuat Q = FQuat::FindBetweenNormals(FVector::UpVector, Delta / Len);
                const float Taper = WidthScale * FMath::Lerp(1.18f, 0.48f, T);
                LightningBoltTransforms.Add(FTransform(Q, Mid, FVector(Taper, Taper, float(Len / 100.0) * 1.08f)));
            }
            Prev = Cur;
        }
    };

    // 主干 22 段精细折线电弧（直接从主干拐点生出 3 条尖锐分支，真实感更强）
    AppendChain(SkyTop, GroundEnd, 22, 2350.0f, 2.85f, true);

    const int32 BranchIndices[3] = { 5, 10, 14 };
    const float BranchSides[3] = { -1.0f, 1.0f, -1.0f };
    for (int32 b = 0; b < 3; ++b)
    {
        const int32 NodeIdx = FMath::Clamp(BranchIndices[b], 1, FMath::Max(1, TrunkNodes.Num() - 2));
        const FVector Start = TrunkNodes.IsValidIndex(NodeIdx) ? TrunkNodes[NodeIdx] : FMath::Lerp(SkyTop, GroundEnd, 0.35f + 0.16f * b);
        const float Side = BranchSides[b];
        const FVector End = Start + Lat * (Side * Rng.FRandRange(3600.0f, 7400.0f))
            + FVector(0.0, 0.0, -Rng.FRandRange(4800.0f, 8400.0f));
        AppendChain(Start, End, 6, 1350.0f, b == 2 ? 1.15f : 1.48f, false);
    }
}

void ACareerBridgeGameMode::UpdateDynamicWeatherVisuals(float DeltaSeconds)
{
    const bool bActive = WeatherState.bActive;
    if (!bActive)
    {
        if (AtmosphereMPCInstance && LastWeatherScalars[0] >= 0.0f)
        {
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("SeasonPhase"), 0.0f);
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("RainIntensity"), 0.0f);
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("SnowCoverage"), 0.0f);
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("WindStrength"), 0.15f);
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("LightningFlash"), 0.0f);
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("StormIntensity"), 0.0f);
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("NightFactor"), 0.0f);
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("UrbanEmissiveBoost"), 0.0f);
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("WindPhase"), 0.0f);
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("WorldOriginShiftM"), 0.0f);
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("WorldSkyTheme"), 0.0f);
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("CloudCoverage"), 0.36f);
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("SunsetFactor"), 0.0f);
            for (int32 i = 0; i < 11; ++i) LastWeatherScalars[i] = -1.0f;
            LastWeatherWorldOriginShiftM = -99999.0f;
        }
        if (WeatherFxRoot && bWeatherFxRootVisible)
        {
            WeatherFxRoot->SetActorHiddenInGame(true);
            bWeatherFxRootVisible = false;
        }
        return;
    }

    const float Dt = FMath::Clamp(DeltaSeconds, 0.0005f, 0.05f);
    const float Season = WeatherState.SeasonPhase;
    const float Rain = FMath::Clamp(WeatherState.RainIntensity, 0.0f, 1.0f);
    const float Storm = FMath::Clamp(WeatherState.StormIntensity, 0.0f, 1.0f);
    const float Snow = FMath::Clamp(WeatherState.SnowCoverage, 0.0f, 1.0f);
    const float Wind = FMath::Clamp(WeatherState.WindStrength, 0.0f, 1.0f);
    const float Flash = FMath::Clamp(WeatherState.LightningFlash, 0.0f, 1.0f);
    const float Wet = FMath::Clamp(WeatherState.RoadWetness, 0.0f, 1.0f);
    const float Night = FMath::Clamp(WeatherState.NightFactor, 0.0f, 1.0f);
    const float UrbanEmissive = FMath::Clamp(Night * 1.15f + Storm * 0.55f, 0.0f, 1.50f);

    // 截屏校验 -WeatherLightning 时在拍摄前 0.12s 补发一次闪电，确保雷电劈空正好定格入画
    if (bRequestedWeatherLightning && DriveShotSeconds > 0.0 && DriveShotStartSec >= 0.0)
    {
        const double ShotElapsed = FPlatformTime::Seconds() - DriveShotStartSec;
        if (ShotElapsed >= DriveShotSeconds - 0.14 && ShotElapsed <= DriveShotSeconds - 0.04 && Flash < 0.25f)
        {
            SendJsonCommand(FString::Printf(
                TEXT("{\"op\":\"set_weather_chapter\",\"chapter\":%d,\"instant\":true,\"trigger_lightning\":true,\"lightning_azimuth\":6.0}"),
                RequestedWeatherChapter >= 0 ? RequestedWeatherChapter : 3));
        }
    }

    // 1) 更新全局 MPC 四季气象与动态云穹参数
    ActiveRoadWetness = Wet;
    ActiveSunGlowBase = WeatherState.SunGlow * 0.14f;
    const float SunsetWeight = FMath::Clamp((WeatherState.SunPitch + 22.0f) / 14.0f, 0.0f, 1.0f) * (1.0f - Storm);
    const float SunsetFactor = SunsetWeight * (1.0f - Night * 0.82f);
    const bool bIsTougeMap = bCachedIsTougeMap;
    const bool bIsMetroMap = bCachedIsMetroMap;
    const float WorldSkyTheme = bIsTougeMap ? 1.0f : (bIsMetroMap ? 2.0f : 0.0f);

    // 按当前四季与天时章节平滑推导云量覆盖度，让 7 章天空呈现出迥然不同的云海气象！
    const float LocalSeason = FMath::Fmod(Season + 8.0f, 4.0f);
    const float WSpr = FMath::Clamp(1.0f - FMath::Min(LocalSeason, 4.0f - LocalSeason), 0.0f, 1.0f);
    const float WSum = FMath::Clamp(1.0f - FMath::Abs(LocalSeason - 1.0f), 0.0f, 1.0f);
    const float WAut = FMath::Clamp(1.0f - FMath::Abs(LocalSeason - 2.0f), 0.0f, 1.0f);
    const float WWin = FMath::Clamp(1.0f - FMath::Abs(LocalSeason - 3.0f), 0.0f, 1.0f);
    const float WTot = FMath::Max(WSpr + WSum + WAut + WWin, 1e-4f);
    const float NSpr = WSpr / WTot, NSum = WSum / WTot, NAut = WAut / WTot, NWin = WWin / WTot;
    float CloudCoverage = NSpr * 0.44f + NSum * 0.56f + NAut * 0.48f + NWin * 0.62f;
    CloudCoverage = FMath::Lerp(CloudCoverage, 0.62f, SunsetFactor * 0.85f);
    CloudCoverage = FMath::Lerp(CloudCoverage, 0.72f, Snow * 0.75f);
    CloudCoverage = FMath::Lerp(CloudCoverage, 0.92f, Storm);
    CloudCoverage = FMath::Lerp(CloudCoverage, 0.26f, Night * (1.0f - Storm * 0.8f));

    ActiveSunGlowColor = FMath::Lerp(
        FMath::Lerp(FLinearColor(1.0f, 0.94f, 0.84f, 1.0f), FLinearColor(1.0f, 0.56f, 0.22f, 1.0f), SunsetWeight),
        FLinearColor(0.76f, 0.86f, 1.0f, 1.0f),
        FMath::Max(Snow * 0.7f, Storm));
    ActivePuddleSkyTint = FMath::Lerp(
        FMath::Lerp(FLinearColor(0.36f, 0.66f, 0.96f, 1.0f), FLinearColor(0.95f, 0.54f, 0.28f, 1.0f), SunsetWeight),
        FLinearColor(0.18f, 0.24f, 0.34f, 1.0f) + FLinearColor(0.55f, 0.68f, 0.92f, 0.0f) * Flash,
        Storm);

    if (AtmosphereMPCInstance)
    {
        static const FName WNames[11] = {
            TEXT("SeasonPhase"), TEXT("RainIntensity"), TEXT("SnowCoverage"),
            TEXT("WindStrength"), TEXT("LightningFlash"), TEXT("StormIntensity"),
            TEXT("NightFactor"), TEXT("UrbanEmissiveBoost"),
            TEXT("WorldSkyTheme"), TEXT("CloudCoverage"), TEXT("SunsetFactor"),
        };
        const float WVals[11] = {
            Season, Rain, Snow, Wind, Flash, Storm, Night, UrbanEmissive,
            WorldSkyTheme, CloudCoverage, SunsetFactor,
        };
        for (int32 i = 0; i < 11; ++i)
        {
            if (LastWeatherScalars[i] < 0.0f || !FMath::IsNearlyEqual(LastWeatherScalars[i], WVals[i], 0.0002f))
            {
                AtmosphereMPCInstance->SetScalarParameterValue(WNames[i], WVals[i]);
                LastWeatherScalars[i] = WVals[i];
            }
        }
        // 单调平滑积分风相位：彻底杜绝 Time*WindStrength 导致的树木与海面剧烈抖动/倒转
        WeatherWindPhase = FMath::Fmod(WeatherWindPhase + double(Dt) * (1.10 + 1.65 * double(Wind)), 6283.18530718);
        AtmosphereMPCInstance->SetScalarParameterValue(TEXT("WindPhase"), float(WeatherWindPhase));
        const float OriginShiftM = float(CellShiftCm * 0.01);
        if (!FMath::IsNearlyEqual(LastWeatherWorldOriginShiftM, OriginShiftM, 0.01f))
        {
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("WorldOriginShiftM"), OriginShiftM);
            LastWeatherWorldOriginShiftM = OriginShiftM;
        }
        if (LastWeatherAppliedRoadWetness < 0.0f || !FMath::IsNearlyEqual(LastWeatherAppliedRoadWetness, ActiveRoadWetness, 0.001f))
        {
            AtmosphereMPCInstance->SetScalarParameterValue(TEXT("RoadWetness"), ActiveRoadWetness);
            LastWeatherAppliedRoadWetness = ActiveRoadWetness;
        }
        if (!LastWeatherAppliedSunGlowCol.Equals(ActiveSunGlowColor, 0.002f))
        {
            AtmosphereMPCInstance->SetVectorParameterValue(TEXT("SunGlowColor"), ActiveSunGlowColor);
            LastWeatherAppliedSunGlowCol = ActiveSunGlowColor;
        }
        if (!LastWeatherAppliedPuddleTint.Equals(ActivePuddleSkyTint, 0.002f))
        {
            AtmosphereMPCInstance->SetVectorParameterValue(TEXT("PuddleSkyTint"), ActivePuddleSkyTint);
            LastWeatherAppliedPuddleTint = ActivePuddleSkyTint;
        }
    }

    // 2) 实时驱动太阳方向、色温、烈日/夕阳/雷暴强弱与闪电高能闪耀（阈值防抖，避免每帧触发全场景阴影与代理重建）
    if (ActiveSunLight)
    {
        if (FMath::Abs(WeatherState.SunPitch - LastSunRotPitch) >= 0.08f
            || FMath::Abs(WeatherState.SunYaw - LastSunRotYaw) >= 0.08f)
        {
            LastSunRotPitch = WeatherState.SunPitch;
            LastSunRotYaw = WeatherState.SunYaw;
            ActiveSunLight->SetActorRotation(FRotator(WeatherState.SunPitch, WeatherState.SunYaw, 0.0));
        }
        if (UDirectionalLightComponent* SunComp = Cast<UDirectionalLightComponent>(ActiveSunLight->GetLightComponent()))
        {
            // 深夜无闪电（流畅/均衡档）关闭微弱月光主定向投影，避免空耗 1+ ms 光栅化百万面 3 级联阴影贴图
            const bool bWantSunShadow = (QualityPresetIdx >= 2) || (Night <= 0.85f) || (Flash >= 0.05f);
            if (bWantSunShadow != bAppliedSunCastShadow)
            {
                SunComp->SetCastShadows(bWantSunShadow);
                bAppliedSunCastShadow = bWantSunShadow;
            }
            const float EffectiveIntensity = FMath::Clamp(FMath::Max(WeatherState.SunIntensity, Night * 360.0f) + Flash * 2600.0f, 220.0f, 6200.0f);
            const float EffectiveTemp = FMath::Lerp(WeatherState.SunTemp, 9600.0f, Flash * 0.78f);
            if (LastSunAppliedIntensity < 0.0f
                || FMath::Abs(EffectiveIntensity - LastSunAppliedIntensity) >= 6.0f
                || FMath::Abs(EffectiveTemp - LastSunAppliedTemp) >= 12.0f
                || Flash > 0.01f)
            {
                LastSunAppliedIntensity = EffectiveIntensity;
                LastSunAppliedTemp = EffectiveTemp;
                SunComp->SetIntensity(EffectiveIntensity);
                SunComp->SetUseTemperature(true);
                SunComp->SetTemperature(EffectiveTemp);

                FLinearColor SunTint = FMath::Lerp(FLinearColor::White, FLinearColor(1.0f, 0.64f, 0.34f, 1.0f), SunsetWeight * (1.0f - Night * 0.85f));
                SunTint = FMath::Lerp(SunTint, FLinearColor(0.38f, 0.48f, 0.68f, 1.0f), Storm * 0.85f);
                SunTint = FMath::Lerp(SunTint, FLinearColor(0.42f, 0.56f, 0.88f, 1.0f), Night * 0.90f);
                SunTint = FMath::Lerp(SunTint, FLinearColor(0.84f, 0.92f, 1.00f, 1.0f), Flash * 0.85f);
                SunComp->SetLightColor(SunTint);
            }
        }
    }

    // 3) 实时驱动 SkyAtmosphere 与 ExponentialHeightFog（按视觉感知阈值增量更新，7 章 × 3 世界差异化天际色温）
    const bool bAtmoDirty = LastWeatherAppliedAtmoStorm < 0.0f
        || FMath::Abs(Storm - LastWeatherAppliedAtmoStorm) >= 0.008f
        || FMath::Abs(SunsetWeight - LastWeatherAppliedAtmoSunset) >= 0.008f
        || FMath::Abs(Snow - LastWeatherAppliedAtmoSnow) >= 0.008f
        || FMath::Abs(Night - LastWeatherAppliedAtmoNight) >= 0.008f
        || FMath::Abs(Flash - LastWeatherAppliedAtmoFlash) >= 0.015f
        || FMath::Abs(LocalSeason - LastWeatherAppliedAtmoSeason) >= 0.025f;
    if (bAtmoDirty)
    {
        LastWeatherAppliedAtmoStorm = Storm;
        LastWeatherAppliedAtmoSunset = SunsetWeight;
        LastWeatherAppliedAtmoSnow = Snow;
        LastWeatherAppliedAtmoNight = Night;
        LastWeatherAppliedAtmoFlash = Flash;
        LastWeatherAppliedAtmoSeason = LocalSeason;

        if (USkyAtmosphereComponent* Atmo = ActiveSkyAtmosphere.Get())
        {
            // 按四季赋予截然不同的高空瑞利色彩：春明丽天青 -> 夏深邃宝石蓝 -> 秋高爽琥珀钴蓝 -> 冬冷冽冰青
            FLinearColor SeasonRayleigh =
                FLinearColor(0.11f, 0.36f, 1.00f, 1.0f) * NSpr
                + FLinearColor(0.065f, 0.28f, 1.00f, 1.0f) * NSum
                + FLinearColor(0.14f, 0.34f, 0.96f, 1.0f) * NAut
                + FLinearColor(0.15f, 0.38f, 0.94f, 1.0f) * NWin;
            if (bIsTougeMap)
            {
                SeasonRayleigh = FMath::Lerp(SeasonRayleigh, FLinearColor(0.06f, 0.25f, 1.00f, 1.0f), 0.28f);
            }
            const float ClearNight = Night * (1.0f - Storm * 0.78f);
            FLinearColor RayleighCol = FMath::Lerp(SeasonRayleigh, FLinearColor(0.22f, 0.30f, 1.00f, 1.0f), SunsetFactor);
            RayleighCol = FMath::Lerp(RayleighCol, FLinearColor(0.18f, 0.28f, 0.58f, 1.0f), Storm * 0.85f);
            RayleighCol = FMath::Lerp(RayleighCol, FLinearColor(0.04f, 0.09f, 0.28f, 1.0f), ClearNight * 0.94f);
            Atmo->SetRayleighScattering(RayleighCol);
            const float RayleighScale = FMath::Lerp(
                FMath::Lerp(0.035f + NSum * 0.006f, 0.044f, SunsetFactor),
                0.020f,
                FMath::Max(Storm * 0.78f, ClearNight * 0.88f));
            Atmo->SetRayleighScatteringScale(RayleighScale);

            FLinearColor SkyLum =
                FLinearColor(0.96f, 1.04f, 1.16f, 1.0f) * NSpr
                + FLinearColor(0.88f, 0.98f, 1.20f, 1.0f) * NSum
                + FLinearColor(1.06f, 0.98f, 1.08f, 1.0f) * NAut
                + FLinearColor(0.90f, 0.98f, 1.18f, 1.0f) * NWin;
            SkyLum = FMath::Lerp(SkyLum, FLinearColor(1.26f, 0.78f, 0.68f, 1.0f), SunsetFactor);
            SkyLum = FMath::Lerp(SkyLum, FLinearColor(0.38f, 0.46f, 0.66f, 1.0f), Storm * 0.88f);
            SkyLum = FMath::Lerp(SkyLum, FLinearColor(0.88f, 0.98f, 1.22f, 1.0f), Snow * 0.55f);
            SkyLum = FMath::Lerp(SkyLum, FLinearColor(0.024f, 0.042f, 0.105f, 1.0f), ClearNight * 0.97f);
            SkyLum += FLinearColor(0.42f, 0.56f, 0.86f, 0.0f) * (Flash * 0.68f);
            Atmo->SetSkyLuminanceFactor(SkyLum);

            const float MieScale = FMath::Lerp(0.0032f + NAut * 0.0012f + (bIsMetroMap ? 0.0014f : 0.0f), 0.0068f, SunsetFactor) + Storm * 0.013f;
            Atmo->SetMieScatteringScale(MieScale);
            FLinearColor MieCol = FMath::Lerp(
                FLinearColor(0.94f, 0.97f, 1.00f),
                FLinearColor(1.00f, 0.56f, 0.26f),
                SunsetFactor);
            MieCol = FMath::Lerp(MieCol, FLinearColor(0.24f, 0.30f, 0.42f), Storm * 0.88f);
            MieCol = FMath::Lerp(MieCol, FLinearColor(0.07f, 0.12f, 0.24f), Night * 0.92f);
            Atmo->SetMieScattering(MieCol);
        }

        // 4) 实时驱动 ExponentialHeightFog（暴雨浓重暗蓝雨幕纵深、夕阳清透金霞绝不发灰糊黄、冬日霜雾、深邃夜幕）
        if (UExponentialHeightFogComponent* Fog = ActiveHeightFog.Get())
        {
            const float BaseDens = FMath::Lerp(0.0095f, 0.0078f, SunsetFactor) + Snow * 0.008f + Night * 0.006f;
            Fog->SetFogDensity(FMath::Lerp(BaseDens * (bIsTougeMap ? 0.86f : 1.0f), 0.062f, Storm));
            const float ClearMaxOp = FMath::Lerp(bIsTougeMap ? 0.36f : 0.32f, 0.24f, SunsetFactor);
            Fog->SetFogMaxOpacity(FMath::Clamp(FMath::Lerp(ClearMaxOp, 0.84f, Storm) + Snow * 0.08f + Night * 0.10f, 0.1f, 0.88f));
            Fog->SetStartDistance(FMath::Lerp(bIsTougeMap ? 16500.0f : 18000.0f, 3400.0f, FMath::Max(Storm, Night * 0.35f)));
            if (bIsTougeMap)
            {
                Fog->SetFogHeightFalloff(0.135f);
                Fog->SecondFogData.FogDensity = FMath::Lerp(0.022f, 0.058f, FMath::Max(Storm, Snow * 0.55f)) * (1.0f - SunsetFactor * 0.45f);
                Fog->SecondFogData.FogHeightFalloff = 0.32f;
                Fog->SecondFogData.FogHeightOffset = -2600.0f;
            }

            FLinearColor FogCol(0.46f, 0.66f, 0.88f, 1.0f);
            FogCol = FMath::Lerp(FogCol, FLinearColor(0.76f, 0.50f, 0.36f, 1.0f), SunsetWeight * (1.0f - Night));
            FogCol = FMath::Lerp(FogCol, FLinearColor(0.11f, 0.15f, 0.23f, 1.0f), Storm * 0.92f);
            FogCol = FMath::Lerp(FogCol, FLinearColor(0.74f, 0.82f, 0.92f, 1.0f), Snow * 0.75f);
            FogCol = FMath::Lerp(FogCol, FLinearColor(0.032f, 0.052f, 0.115f, 1.0f), Night * 0.94f);
            FogCol += FLinearColor(0.28f, 0.38f, 0.62f, 0.0f) * (Flash * 0.50f);
            Fog->SetFogInscatteringColor(FogCol);

            FLinearColor DirCol = FMath::Lerp(
                FMath::Lerp(FLinearColor(0.95f, 0.86f, 0.68f), FLinearColor(1.00f, 0.58f, 0.22f), SunsetWeight * (1.0f - Night)),
                FLinearColor(0.18f, 0.24f, 0.36f),
                Storm);
            DirCol = FMath::Lerp(DirCol, FLinearColor(0.08f, 0.14f, 0.28f), Night * 0.90f);
            Fog->SetDirectionalInscatteringColor(DirCol);
        }

        // 5) 实时驱动 SkyLight 强度与色温（由 bRealTimeCapture 分帧自动捕获天光，彻底消除 RecaptureSky 34ms 卡顿）
        for (const auto& Sky : CalibratedSkyLights)
        {
            if (USkyLightComponent* SkyComp = Sky.Key.Get())
            {
                const float SunsetBoost = Sky.Value * (1.0f + SunsetWeight * (1.0f - Night) * 0.42f);
                const float StormFill = FMath::Lerp(SunsetBoost, Sky.Value * 0.95f, Storm);
                const float NightFill = FMath::Lerp(StormFill, Sky.Value * 1.48f, Night);
                const float FinalSky = FMath::Clamp(NightFill + Flash * 2.2f, 1.05f, 6.8f);
                SkyComp->SetIntensity(FinalSky);
                FLinearColor SkyTint = FMath::Lerp(FLinearColor(0.96f, 0.98f, 1.0f), FLinearColor(1.0f, 0.88f, 0.78f), SunsetWeight * (1.0f - Night) * 0.55f);
                SkyTint = FMath::Lerp(SkyTint, FLinearColor(0.62f, 0.72f, 0.92f), Storm * 0.82f);
                SkyTint = FMath::Lerp(SkyTint, FLinearColor(0.45f, 0.60f, 0.95f), Night * 0.86f);
                SkyTint = FMath::Lerp(SkyTint, FLinearColor(0.86f, 0.93f, 1.0f), Flash * 0.85f);
                SkyComp->SetLightColor(SkyTint);
            }
        }
    }

    // 3b) 实时驱动 Epic Nubis 生产级 VolumetricCloud（按真实大气 Nubis 尺度：2.0..3.5 km 云底 + 4.5..9.0 km 厚积云塔 + 7 章天时 × 3 世界动态云量/云型/雷暴闪电！）
    if (UVolumetricCloudComponent* Cloud = ActiveVolumetricCloud.Get())
    {
        float TargetBottom = NSpr * 2.65f + NSum * 2.25f + NAut * 3.40f + NWin * 2.05f;
        float TargetHeight = NSpr * 5.60f + NSum * 8.40f + NAut * 4.60f + NWin * 5.40f;
        TargetBottom = FMath::Lerp(TargetBottom, 2.50f, SunsetFactor);
        TargetHeight = FMath::Lerp(TargetHeight, 6.20f, SunsetFactor);
        TargetBottom = FMath::Lerp(TargetBottom, 1.55f, Storm);
        TargetHeight = FMath::Lerp(TargetHeight, 9.00f, Storm);
        TargetBottom = FMath::Lerp(TargetBottom, 3.20f, Night * (1.0f - Storm * 0.85f));
        TargetHeight = FMath::Lerp(TargetHeight, 4.40f, Night * (1.0f - Storm * 0.85f));
        TargetBottom += CloudPlanetOffsetKm;

        // Epic m_SimpleVolumetricCloud_Inst 标定：-0.26 极稀通透月云 / -0.07 春晴疏朗白云 / -0.06 盛夏高耸雕塑积云 / -0.04 夕阳错落火烧云 / +0.26 暴雨雷暴云墙
        float EpicCov = NSpr * (-0.07f) + NSum * (-0.06f) + NAut * (-0.11f) + NWin * 0.12f;
        EpicCov = FMath::Lerp(EpicCov, -0.04f, SunsetFactor);
        EpicCov = FMath::Lerp(EpicCov, 0.14f, Snow * 0.72f);
        EpicCov = FMath::Lerp(EpicCov, 0.26f, Storm);
        EpicCov = FMath::Lerp(EpicCov, -0.26f, Night * (1.0f - Storm * 0.88f));

        float EpicDens = NSpr * 0.022f + NSum * 0.030f + NAut * 0.018f + NWin * 0.024f;
        EpicDens = FMath::Lerp(EpicDens, 0.026f, SunsetFactor);
        EpicDens = FMath::Lerp(EpicDens, 0.038f, Storm);
        EpicDens = FMath::Lerp(EpicDens, 0.010f, Night * (1.0f - Storm * 0.88f));

        const bool bCloudGeomDirty = LastCloudStorm < 0.0f
            || FMath::Abs(Storm - LastCloudStorm) >= 0.02f
            || FMath::Abs(TargetBottom - LastCloudBottomKm) >= 0.08f
            || FMath::Abs(TargetHeight - LastCloudHeightKm) >= 0.08f;
        if (bCloudGeomDirty)
        {
            LastCloudStorm = Storm;
            LastCloudBottomKm = TargetBottom;
            LastCloudHeightKm = TargetHeight;
            Cloud->SetLayerBottomAltitude(TargetBottom);
            Cloud->SetLayerHeight(TargetHeight);
            FLinearColor GroundBounce = FMath::Lerp(
                FLinearColor(0.30f, 0.36f, 0.44f, 1.0f),
                FLinearColor(0.56f, 0.28f, 0.18f, 1.0f),
                SunsetFactor);
            GroundBounce = FMath::Lerp(GroundBounce, FLinearColor(0.05f, 0.07f, 0.12f, 1.0f), Storm);
            GroundBounce = FMath::Lerp(GroundBounce, FLinearColor(0.08f, 0.11f, 0.20f, 1.0f), Night * 0.85f);
            Cloud->SetGroundAlbedo(GroundBounce.ToFColor(true));
        }

        const bool bCloudMatDirty = ActiveVolumetricCloudMID != nullptr && (
            bCloudGeomDirty
            || FMath::Abs(EpicCov - LastCloudCoverage) >= 0.008f
            || FMath::Abs(EpicDens - LastCloudDensity) >= 0.001f
            || FMath::Abs(Flash - LastCloudFlash) >= 0.015f);
        if (bCloudMatDirty)
        {
            LastCloudCoverage = EpicCov;
            LastCloudDensity = EpicDens;
            LastCloudFlash = Flash;

            ActiveVolumetricCloudMID->SetScalarParameterValue(TEXT("Cloud_GlobalCoverage"), EpicCov);
            ActiveVolumetricCloudMID->SetScalarParameterValue(TEXT("Cloud_GlobalDensity"), EpicDens);
            ActiveVolumetricCloudMID->SetScalarParameterValue(TEXT("StormClouds"), FMath::Clamp(Storm * 0.90f, 0.0f, 1.0f));

            // 云体反照率（春洁白 / 夏亮白暖顶 / 夕阳珊瑚金红 / 冬冷银 / 夜冷靛月光）
            FLinearColor CloudAlb =
                FLinearColor(0.98f, 0.99f, 1.00f, 0.50f) * NSpr
                + FLinearColor(1.00f, 0.99f, 0.97f, 0.52f) * NSum
                + FLinearColor(1.00f, 0.96f, 0.91f, 0.48f) * NAut
                + FLinearColor(0.90f, 0.94f, 1.00f, 0.50f) * NWin;
            CloudAlb = FMath::Lerp(CloudAlb, FLinearColor(1.00f, 0.84f, 0.72f, 0.52f), SunsetFactor);
            CloudAlb = FMath::Lerp(CloudAlb, FLinearColor(0.42f, 0.54f, 0.78f, 0.46f), Night * (1.0f - Storm * 0.85f));
            ActiveVolumetricCloudMID->SetVectorParameterValue(TEXT("Cloud_AlbedoColor"), CloudAlb);

            // 雷暴厚云钢青暗灰基底（保留清晰翻滚云团层次绝不死黑）+ 内置云内电闪（Epic VT_Lightning）
            const FLinearColor StormAlb(0.40f, 0.46f, 0.58f, 0.38f);
            ActiveVolumetricCloudMID->SetVectorParameterValue(TEXT("Storm_AlbedoColor"), StormAlb);
            const float LightPulse = Storm * (0.25f + Flash * 16.0f);
            ActiveVolumetricCloudMID->SetVectorParameterValue(
                TEXT("Storm_LightningColor"),
                FLinearColor(0.68f * LightPulse, 0.84f * LightPulse, 1.00f * LightPulse, 1.0f));

            // 云型轮廓（R=积云, G=层云, B=浓积塔云, A=高度对比）随 7 章天时自然演化
            FLinearColor CloudType =
                FLinearColor(1.00f, 0.22f, 0.82f, 2.00f) * NSpr
                + FLinearColor(1.00f, 0.14f, 1.00f, 2.00f) * NSum
                + FLinearColor(0.75f, 0.92f, 0.35f, 1.45f) * NAut
                + FLinearColor(0.85f, 1.00f, 0.50f, 1.75f) * NWin;
            CloudType = FMath::Lerp(CloudType, FLinearColor(1.00f, 0.52f, 0.72f, 1.90f), SunsetFactor);
            CloudType = FMath::Lerp(CloudType, FLinearColor(1.00f, 1.00f, 1.00f, 2.00f), Storm);
            ActiveVolumetricCloudMID->SetVectorParameterValue(TEXT("Layout_CloudType"), CloudType);
        }
    }

    // 6) 相机微曝光补偿（阈值防抖，仅在曝光/泛光实际变化时写入 PostProcessSettings）
    if (ChaseCamera)
    {
        if (UCameraComponent* Camera = ChaseCamera->GetCameraComponent())
        {
            const float TargetExp = 1.28f - Storm * 0.18f + SunsetWeight * (1.0f - Night) * 0.22f - Snow * 0.12f + Night * 0.82f + Flash * 0.16f;
            const float TargetBloom = 0.14f + SunsetWeight * 0.12f + Night * 0.34f + Flash * 0.36f;
            const float TargetThresh = FMath::Lerp(2.25f, 1.32f, Night);
            if (!FMath::IsNearlyEqual(LastAppliedCamExp, TargetExp, 0.002f)
                || !FMath::IsNearlyEqual(LastAppliedCamBloom, TargetBloom, 0.002f)
                || !FMath::IsNearlyEqual(LastAppliedCamBloomThresh, TargetThresh, 0.005f))
            {
                LastAppliedCamExp = TargetExp;
                LastAppliedCamBloom = TargetBloom;
                LastAppliedCamBloomThresh = TargetThresh;
                FPostProcessSettings& PP = Camera->PostProcessSettings;
                PP.bOverride_AutoExposureBias = true;
                PP.AutoExposureBias = TargetExp;
                PP.bOverride_BloomIntensity = true;
                PP.BloomIntensity = TargetBloom;
                PP.bOverride_BloomThreshold = true;
                PP.BloomThreshold = TargetThresh;
            }
        }
    }

    // 7) 3D 飘零落叶/樱花瓣/雪花 + 倾盆斜雨 + 多分支电弧闪电 + 湿地后轮水雾喷溅
    EnsureWeatherFxActors();
    if (!WeatherFxRoot || !WeatherLeafISM || !WeatherRainISM || !WeatherBoltISM)
    {
        return;
    }
    if (!bWeatherFxRootVisible)
    {
        WeatherFxRoot->SetActorHiddenInGame(false);
        bWeatherFxRootVisible = true;
    }

    const FVector Anchor = ChaseCamera ? ChaseCamera->GetActorLocation() : CarPosCm;
    const FVector Fwd = ChaseCamera ? ChaseCamera->GetActorForwardVector().GetSafeNormal2D() : FVector(1.0, 0.0, 0.0);
    const FVector Rgt(-Fwd.Y, Fwd.X, 0.0);
    const FVector CarVelCm = SimTargetVelCm;
    const double TimeNow = Elapsed;
    const bool bCockpitView = (CameraModeIdx == 3);
    const FVector CarFwdVec = CarRenderQuat.GetForwardVector();
    const FVector CarRgtVec = CarRenderQuat.GetRightVector();
    auto IsInsideCabinBubble = [&](const FVector& Pt) -> bool
    {
        if (!bCockpitView)
        {
            return false;
        }
        if ((Pt - Anchor).SizeSquared() < 165.0 * 165.0)
        {
            return true;
        }
        const FVector Rel = Pt - CarPosCm;
        const double Along = FVector::DotProduct(Rel, CarFwdVec);
        const double Side = FVector::DotProduct(Rel, CarRgtVec);
        return FMath::Abs(Along) < 195.0 && FMath::Abs(Side) < 110.0 && Rel.Z > -10.0 && Rel.Z < 155.0;
    };

    // 7a) 飘零落叶 / 樱瓣 / 雪花（菜单/车库自动适度降密；仅更新活跃区与刚失活槽位）
    const float MenuFxScale = (RacePhaseCode == 0) ? 0.55f : 1.0f;
    const float FxQualityScale = ((QualityPresetIdx == 0) ? 0.55f : ((QualityPresetIdx == 1) ? 0.78f : 1.00f)) * MenuFxScale;
    const int32 TotalLeaves = LeafParticles.Num();
    const int32 ActiveLeaves = FMath::Clamp(
        FMath::RoundToInt(float(TotalLeaves) * FMath::Clamp(WeatherState.LeafRate, 0.0f, 1.0f) * FxQualityScale),
        0, TotalLeaves);
    const bool bSnowMode = (WeatherState.LeafKind == 3 || Snow > 0.55f);
    const float FallSpeedCm = bSnowMode ? 135.0f : (WeatherState.LeafKind == 0 ? 155.0f : 195.0f);
    const float WindLatCm = (120.0f + 560.0f * Wind) * FMath::Sin(float(TimeNow) * 0.42f + 0.7f);
    const float CarFwdSpeedCm = float(FVector::DotProduct(CarVelCm, Fwd));
    const FTransform HiddenXform(FRotator::ZeroRotator, FVector(0.0, 0.0, -50000.0), FVector::ZeroVector);

    if (ActiveLeaves > 0)
    {
        if (!bWeatherLeafVisible)
        {
            WeatherLeafISM->SetVisibility(true, false);
            bWeatherLeafVisible = true;
            LastActiveLeaves = TotalLeaves;
        }
        if (LeafXformScratch.Num() != TotalLeaves)
        {
            LeafXformScratch.Init(HiddenXform, TotalLeaves);
            LastActiveLeaves = TotalLeaves;
        }
        const int32 UpdateLeaves = FMath::Max(ActiveLeaves, LastActiveLeaves);
        for (int32 i = 0; i < UpdateLeaves; ++i)
        {
            if (i >= ActiveLeaves)
            {
                LeafXformScratch[i] = HiddenXform;
                continue;
            }
            FWeatherParticle& P = LeafParticles[i];
            const float Flutter = FMath::Sin(float(TimeNow) * (2.6f + Wind * 2.2f) + P.Phase);
            const float Flutter2 = FMath::Cos(float(TimeNow) * 1.9f + P.Phase * 1.7f);

            P.LocalOffsetCm.X -= (CarFwdSpeedCm * 0.78f + 160.0f * Wind) * Dt;
            P.LocalOffsetCm.Y += (WindLatCm + Flutter * (bSnowMode ? 120.0f : 240.0f)) * Dt;
            P.LocalOffsetCm.Z -= (FallSpeedCm * (0.78f + 0.42f * (0.5f + 0.5f * Flutter2))) * Dt;

            const FVector WorldPos = Anchor + Fwd * P.LocalOffsetCm.X + Rgt * P.LocalOffsetCm.Y + FVector(0.0, 0.0, P.LocalOffsetCm.Z - 320.0);
            const FVector FromCar = WorldPos - CarPosCm;
            const double DistSq = FromCar.SizeSquared();
            if (DistSq < 280000.0 && CarSpeedKph > 20.0)
            {
                const float WakeBoost = float(FMath::Clamp(CarSpeedKph / 120.0, 0.2, 2.2)) * float(1.0 - DistSq / 280000.0);
                const float SideSign = (FVector::DotProduct(FromCar, Rgt) >= 0.0) ? 1.0f : -1.0f;
                P.LocalOffsetCm.Y += SideSign * 620.0f * WakeBoost * Dt;
                P.LocalOffsetCm.Z += 340.0f * WakeBoost * Dt;
                P.Rot.Pitch += 420.0f * WakeBoost * Dt;
                P.Rot.Roll += 520.0f * WakeBoost * Dt;
            }

            if (P.LocalOffsetCm.X < -1600.0) P.LocalOffsetCm.X += 7200.0;
            else if (P.LocalOffsetCm.X > 5600.0) P.LocalOffsetCm.X -= 7200.0;
            if (P.LocalOffsetCm.Y < -2400.0) P.LocalOffsetCm.Y += 4800.0;
            else if (P.LocalOffsetCm.Y > 2400.0) P.LocalOffsetCm.Y -= 4800.0;
            if (P.LocalOffsetCm.Z < 20.0) P.LocalOffsetCm.Z += 1520.0;
            else if (P.LocalOffsetCm.Z > 1580.0) P.LocalOffsetCm.Z -= 1520.0;

            P.Rot.Pitch += P.SpinDeg.X * (0.65f + Wind) * Dt;
            P.Rot.Yaw += P.SpinDeg.Y * (0.55f + Wind * 0.8f) * Dt;
            P.Rot.Roll += P.SpinDeg.Z * (0.65f + Wind) * Dt;

            const FVector FinalWorld = Anchor + Fwd * P.LocalOffsetCm.X + Rgt * P.LocalOffsetCm.Y + FVector(0.0, 0.0, P.LocalOffsetCm.Z - 260.0);
            if (IsInsideCabinBubble(FinalWorld))
            {
                LeafXformScratch[i] = HiddenXform;
            }
            else
            {
                const float SizeMult = bSnowMode ? 0.58f : (WeatherState.LeafKind == 0 ? 0.72f : 1.08f);
                LeafXformScratch[i] = FTransform(P.Rot, FinalWorld, FVector(P.Scale * SizeMult));
            }
        }
        LastActiveLeaves = ActiveLeaves;
        WeatherLeafISM->BatchUpdateInstancesTransforms(0, TArrayView<const FTransform>(LeafXformScratch.GetData(), UpdateLeaves), true, true, true);
    }
    else if (bWeatherLeafVisible)
    {
        WeatherLeafISM->SetVisibility(false, false);
        bWeatherLeafVisible = false;
        LastActiveLeaves = 0;
    }

    // 7b) 倾盆斜落雨丝（仅下雨时更新并显示，晴天零 CPU/GPU 开销）
    const int32 TotalRain = RainParticles.Num();
    const int32 ActiveRain = (Rain > 0.02f)
        ? FMath::Clamp(FMath::RoundToInt(float(TotalRain) * Rain * FxQualityScale), 0, TotalRain)
        : 0;
    if (ActiveRain > 0)
    {
        if (!bWeatherRainVisible)
        {
            WeatherRainISM->SetVisibility(true, false);
            bWeatherRainVisible = true;
            LastActiveRain = TotalRain;
        }
        if (RainXformScratch.Num() != TotalRain)
        {
            RainXformScratch.Init(HiddenXform, TotalRain);
            LastActiveRain = TotalRain;
        }
        const int32 UpdateRain = FMath::Max(ActiveRain, LastActiveRain);
        const FVector RelRainVel = FVector(-CarFwdSpeedCm * 0.42f - 280.0f * Wind, WindLatCm * 1.4f, -2350.0f);
        const FVector WorldRainDir = (Fwd * RelRainVel.X + Rgt * RelRainVel.Y + FVector(0.0, 0.0, RelRainVel.Z)).GetSafeNormal();
        const FQuat RainAlignQ = FQuat::FindBetweenNormals(FVector::DownVector, WorldRainDir);
        const float StretchZ = 1.0f + FMath::Clamp(float(CarSpeedKph) / 140.0f, 0.0f, 1.35f) * 0.65f;

        for (int32 i = 0; i < UpdateRain; ++i)
        {
            if (i >= ActiveRain)
            {
                RainXformScratch[i] = HiddenXform;
                continue;
            }
            FWeatherParticle& P = RainParticles[i];
            P.LocalOffsetCm.X += RelRainVel.X * Dt;
            P.LocalOffsetCm.Y += RelRainVel.Y * Dt;
            P.LocalOffsetCm.Z += RelRainVel.Z * Dt;

            if (P.LocalOffsetCm.X < -900.0) P.LocalOffsetCm.X += 5300.0;
            else if (P.LocalOffsetCm.X > 4400.0) P.LocalOffsetCm.X -= 5300.0;
            if (P.LocalOffsetCm.Y < -2000.0) P.LocalOffsetCm.Y += 4000.0;
            else if (P.LocalOffsetCm.Y > 2000.0) P.LocalOffsetCm.Y -= 4000.0;
            if (P.LocalOffsetCm.Z < -120.0) P.LocalOffsetCm.Z += 1860.0;
            else if (P.LocalOffsetCm.Z > 1760.0) P.LocalOffsetCm.Z -= 1860.0;

            const FVector FinalWorld = Anchor + Fwd * P.LocalOffsetCm.X + Rgt * P.LocalOffsetCm.Y + FVector(0.0, 0.0, P.LocalOffsetCm.Z - 220.0);
            if (IsInsideCabinBubble(FinalWorld))
            {
                RainXformScratch[i] = HiddenXform;
            }
            else
            {
                RainXformScratch[i] = FTransform(RainAlignQ, FinalWorld, FVector(P.Scale * 0.85f, P.Scale * 0.85f, P.Scale * StretchZ));
            }
        }
        LastActiveRain = ActiveRain;
        WeatherRainISM->BatchUpdateInstancesTransforms(0, TArrayView<const FTransform>(RainXformScratch.GetData(), UpdateRain), true, true, true);
    }
    else if (bWeatherRainVisible)
    {
        WeatherRainISM->SetVisibility(false, false);
        bWeatherRainVisible = false;
        LastActiveRain = 0;
    }

    // 7c) 3D 多分支锯齿电弧闪电（仅闪击瞬间显示与提交，平时零开销）
    if (Flash > 0.04f && WeatherState.LightningSeq > 0)
    {
        if (!bWeatherBoltVisible)
        {
            WeatherBoltISM->SetVisibility(true, false);
            bWeatherBoltVisible = true;
        }
        const int32 BoltPool = WeatherBoltISM->GetInstanceCount();
        if (BoltXformScratch.Num() != BoltPool)
        {
            BoltXformScratch.SetNumUninitialized(BoltPool);
        }
        if (WeatherState.LightningSeq != RenderedLightningSeq || LightningBoltTransforms.Num() == 0)
        {
            RenderedLightningSeq = WeatherState.LightningSeq;
            RebuildLightningBoltGeometry(WeatherState.LightningAzimuth, WeatherState.LightningSeq);
        }
        const float ThickPulse = 0.72f + 0.65f * Flash;
        for (int32 i = 0; i < BoltPool; ++i)
        {
            if (LightningBoltTransforms.IsValidIndex(i))
            {
                FTransform T = LightningBoltTransforms[i];
                FVector S = T.GetScale3D();
                S.X *= ThickPulse;
                S.Y *= ThickPulse;
                T.SetScale3D(S);
                BoltXformScratch[i] = T;
            }
            else
            {
                BoltXformScratch[i] = HiddenXform;
            }
        }
        WeatherBoltISM->BatchUpdateInstancesTransforms(0, BoltXformScratch, true, true, true);
    }
    else if (bWeatherBoltVisible)
    {
        WeatherBoltISM->SetVisibility(false, false);
        bWeatherBoltVisible = false;
    }

    // 7d) 暴雨湿地后轮高速水雾喷溅（干燥时完全隐藏且零 GPU 提交，驾驶舱内严格屏蔽）
    if (WeatherSprayISM)
    {
        const float SprayStrength = FMath::Clamp((Rain - 0.16f) / 0.65f, 0.0f, 1.0f);
        const float PlayerSpeedFactor = FMath::Clamp(float((CarSpeedKph - 35.0) / 110.0), 0.0f, 1.25f);
        if (SprayStrength > 0.02f)
        {
            if (!bWeatherSprayVisible)
            {
                WeatherSprayISM->SetVisibility(true, false);
                bWeatherSprayVisible = true;
            }
            const int32 SprayPool = SprayParticles.Num();
            if (SprayXformScratch.Num() != SprayPool)
            {
                SprayXformScratch.SetNumUninitialized(SprayPool);
            }
            const int32 PlayerSlots = FMath::Min(40, SprayPool);
            const FVector CarUp = CarRenderQuat.GetUpVector();
            const double TrailLenCm = FMath::Clamp(260.0 + CarSpeedKph * 3.8, 260.0, 880.0);

            for (int32 i = 0; i < PlayerSlots; ++i)
            {
                FWeatherParticle& P = SprayParticles[i];
                if (PlayerSpeedFactor <= 0.02f || bCockpitView)
                {
                    SprayXformScratch[i] = HiddenXform;
                    continue;
                }
                P.Phase = FMath::Fmod(P.Phase + Dt * (1.85f + PlayerSpeedFactor * 1.45f), 1.0f);
                const float Age = P.Phase;
                const float SideSign = (i & 1) ? 1.0f : -1.0f;
                const double BackDist = 185.0 + Age * TrailLenCm;
                const double LatSpread = SideSign * (76.0 + Age * (58.0 + 36.0 * P.SpinDeg.Z));
                const double RiseZ = 24.0 + Age * (95.0 + 55.0 * PlayerSpeedFactor) + FMath::Sin(Age * PI) * 28.0;
                const FVector WorldPos = CarPosCm - CarFwdVec * BackDist + CarRgtVec * LatSpread + CarUp * RiseZ;
                const float Env = FMath::Sin(Age * PI) * SprayStrength * FMath::Min(PlayerSpeedFactor, 1.0f);
                if (Env <= 0.03f || IsInsideCabinBubble(WorldPos))
                {
                    SprayXformScratch[i] = HiddenXform;
                }
                else
                {
                    const float S = P.Scale * FMath::Lerp(0.52f, 1.72f, Age) * (0.65f + 0.45f * Env);
                    const FRotator R(P.SpinDeg.X, P.SpinDeg.Y + float(TimeNow) * (38.0f + 22.0f * P.SpinDeg.Z), 0.0f);
                    SprayXformScratch[i] = FTransform(R, WorldPos, FVector(S, S, S * 0.78f));
                }
            }

            // 剩余 24 枚水雾分配给视野前方最近的 3 辆高速社会车辆后轮
            TArray<int32, TInlineAllocator<4>> NearTraffic;
            for (int32 t = 0; t < LatestTrafficStates.Num(); ++t)
            {
                const FTrafficCarState& Ts = LatestTrafficStates[t];
                if (Ts.SpeedMps < 11.0)
                {
                    continue;
                }
                const double D2 = (Ts.WorldPosCm - CarPosCm).SizeSquared();
                if (D2 < 7500.0 * 7500.0)
                {
                    NearTraffic.Add(t);
                    if (NearTraffic.Num() >= 3)
                    {
                        break;
                    }
                }
            }
            for (int32 i = PlayerSlots; i < SprayPool; ++i)
            {
                const int32 LocalIdx = i - PlayerSlots;
                const int32 CarSlot = LocalIdx / 8;
                if (!NearTraffic.IsValidIndex(CarSlot))
                {
                    SprayXformScratch[i] = HiddenXform;
                    continue;
                }
                const FTrafficCarState& Ts = LatestTrafficStates[NearTraffic[CarSlot]];
                FWeatherParticle& P = SprayParticles[i];
                const float TfSpeedFactor = FMath::Clamp(float((Ts.SpeedMps * 3.6 - 35.0) / 100.0), 0.0f, 1.0f);
                P.Phase = FMath::Fmod(P.Phase + Dt * (1.75f + TfSpeedFactor * 1.25f), 1.0f);
                const float Age = P.Phase;
                const FQuat TQ = Ts.Rot.Quaternion();
                const FVector TFwd = TQ.GetForwardVector();
                const FVector TRgt = TQ.GetRightVector();
                const float SideSign = (LocalIdx & 1) ? 1.0f : -1.0f;
                const FVector WorldPos = Ts.WorldPosCm - TFwd * (195.0 + Age * 420.0)
                    + TRgt * (SideSign * (76.0 + Age * 52.0))
                    + FVector(0.0, 0.0, 26.0 + Age * 95.0);
                const float Env = FMath::Sin(Age * PI) * SprayStrength * TfSpeedFactor;
                if (Env <= 0.03f || IsInsideCabinBubble(WorldPos))
                {
                    SprayXformScratch[i] = HiddenXform;
                }
                else
                {
                    const float S = P.Scale * FMath::Lerp(0.50f, 1.55f, Age) * (0.65f + 0.40f * Env);
                    const FRotator R(P.SpinDeg.X, P.SpinDeg.Y + float(TimeNow) * 32.0f, 0.0f);
                    SprayXformScratch[i] = FTransform(R, WorldPos, FVector(S, S, S * 0.78f));
                }
            }
            WeatherSprayISM->BatchUpdateInstancesTransforms(0, SprayXformScratch, true, true, true);
        }
        else if (bWeatherSprayVisible)
        {
            WeatherSprayISM->SetVisibility(false, false);
            bWeatherSprayVisible = false;
        }
    }

    // 8) 都会高架/商业街/下穿隧道动态路灯光源池（随车平滑跟踪，昏暗/夜间/隧道真实照亮路面与车身）
    UpdateMetroStreetLights();
}

void ACareerBridgeGameMode::EnsureDynamicLightPools()
{
    UWorld* World = GetWorld();
    if (!World)
    {
        return;
    }
    if (IsValid(DynamicLightPoolRoot) && DynamicLightPoolRoot->GetWorld() == World
        && NpcHeadLights.Num() == MAX_NPC_HEAD_LIGHTS)
    {
        return;
    }
    NpcHeadLights.Reset();
    for (int32 i = 0; i < MAX_NPC_HEAD_LIGHTS; ++i)
    {
        NpcHeadLightAppliedCd[i] = -1.f;
        NpcHeadLightAppliedTone[i] = -1;
    }

    FActorSpawnParameters Params;
    Params.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
    DynamicLightPoolRoot = World->SpawnActor<AActor>(AActor::StaticClass(), FVector::ZeroVector, FRotator::ZeroRotator, Params);
    if (!DynamicLightPoolRoot)
    {
        return;
    }
    USceneComponent* Root = NewObject<USceneComponent>(DynamicLightPoolRoot, TEXT("DynamicLightPoolRoot"));
    Root->SetMobility(EComponentMobility::Movable);
    DynamicLightPoolRoot->SetRootComponent(Root);
    Root->RegisterComponent();

    for (int32 i = 0; i < MAX_NPC_HEAD_LIGHTS; ++i)
    {
        USpotLightComponent* Spot = NewObject<USpotLightComponent>(DynamicLightPoolRoot,
            *FString::Printf(TEXT("NpcHeadLight_%d"), i));
        Spot->SetupAttachment(Root);
        Spot->SetMobility(EComponentMobility::Movable);
        Spot->SetCastShadows(false);
        Spot->SetAffectTranslucentLighting(false);
        Spot->SetIntensityUnits(ELightUnits::Candelas);
        Spot->SetIntensity(360000.0f);
        Spot->SetInnerConeAngle(14.0f);
        Spot->SetOuterConeAngle(36.0f);
        Spot->SetAttenuationRadius(5200.0f);
        Spot->SetVolumetricScatteringIntensity(0.0f);
        Spot->SetVisibility(false);
        Spot->RegisterComponent();
        NpcHeadLights.Add(Spot);
    }
}

void ACareerBridgeGameMode::UpdateMetroStreetLights()
{
    UWorld* World = GetWorld();
    if (!World)
    {
        return;
    }
    const bool bIsMetroMap = bCachedIsMetroMap;
    const int32 N = SplinePts.Num();
    if (!bIsMetroMap || N < 50)
    {
        if (IsValid(MetroFixedLightsRoot))
        {
            MetroFixedLightsRoot->Destroy();
            MetroFixedLightsRoot = nullptr;
            MetroFixedStreetLights.Reset();
            MetroFixedStreetLightPosCm.Reset();
            MetroFixedTunnelLights.Reset();
            MetroFixedTunnelLightPosCm.Reset();
            bAnyMetroStreetLightVisible = false;
            bAnyMetroTunnelLightVisible = false;
            AppliedMetroStreetLightMix = -1.0f;
        }
        return;
    }

    // 一次性沿全线 5.9 km 真实灯头物理坐标固定构建所有路灯与隧道顶灯（永不随车移动或逐盏跳亮！）
    if (!IsValid(MetroFixedLightsRoot) || MetroFixedLightsRoot->GetWorld() != World)
    {
        MetroFixedStreetLights.Reset();
        MetroFixedStreetLightPosCm.Reset();
        MetroFixedTunnelLights.Reset();
        MetroFixedTunnelLightPosCm.Reset();
        bAnyMetroStreetLightVisible = false;
        bAnyMetroTunnelLightVisible = false;
        AppliedMetroStreetLightMix = -1.0f;

        FActorSpawnParameters Params;
        Params.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
        MetroFixedLightsRoot = World->SpawnActor<AActor>(AActor::StaticClass(), FVector::ZeroVector, FRotator::ZeroRotator, Params);
        if (!MetroFixedLightsRoot)
        {
            return;
        }
        USceneComponent* Root = NewObject<USceneComponent>(MetroFixedLightsRoot, TEXT("MetroFixedLightsRoot"));
        Root->SetMobility(EComponentMobility::Movable);
        MetroFixedLightsRoot->SetRootComponent(Root);
        Root->RegisterComponent();

        constexpr int32 LampStep = 25;
        int32 StreetIdx = 0;
        for (int32 i = 0; i < N; i += LampStep)
        {
            const FVector C = SplinePts[i].PosCm;
            if (C.Z <= -510.0)
            {
                continue;
            }
            const bool bUnderOverpass = (FMath::Abs(C.Z) < 60.0 && FMath::Abs(C.Y) < 1000.0 && C.X >= 31500.0 && C.X <= 36500.0);
            if (bUnderOverpass)
            {
                continue;
            }
            const FVector LampPos = C + FVector(0.0, 0.0, 885.0);
            UPointLightComponent* Pt = NewObject<UPointLightComponent>(MetroFixedLightsRoot,
                *FString::Printf(TEXT("MetroStreetPt_%d"), StreetIdx++));
            Pt->SetupAttachment(Root);
            Pt->SetMobility(EComponentMobility::Movable);
            Pt->SetWorldLocation(LampPos);
            Pt->SetCastShadows(false);
            Pt->SetAffectTranslucentLighting(false);
            Pt->SetIntensityUnits(ELightUnits::Candelas);
            Pt->bUseInverseSquaredFalloff = true;
            Pt->SetSourceRadius(65.0f);
            Pt->SetSoftSourceRadius(110.0f);
            Pt->SetSourceLength(0.0f);
            Pt->SetAttenuationRadius(2450.0f);
            Pt->SetLightColor(FLinearColor(1.00f, 0.78f, 0.46f));
            Pt->SetIntensity(0.0f);
            Pt->SetVolumetricScatteringIntensity(0.0f);
            Pt->SetVisibility(false);
            Pt->RegisterComponent();
            MetroFixedStreetLights.Add(Pt);
            MetroFixedStreetLightPosCm.Add(LampPos);
        }

        int32 TunnelIdx = 0;
        for (int32 i = 0; i < N; i += 18)
        {
            const FVector C = SplinePts[i].PosCm;
            if (C.Z > -510.0)
            {
                continue;
            }
            const FVector TunnelPos = C + FVector(0.0, 0.0, 565.0);
            UPointLightComponent* Pt = NewObject<UPointLightComponent>(MetroFixedLightsRoot,
                *FString::Printf(TEXT("MetroTunnelPt_%d"), TunnelIdx++));
            Pt->SetupAttachment(Root);
            Pt->SetMobility(EComponentMobility::Movable);
            Pt->SetWorldLocation(TunnelPos);
            Pt->SetCastShadows(false);
            Pt->SetAffectTranslucentLighting(false);
            Pt->SetIntensityUnits(ELightUnits::Candelas);
            Pt->bUseInverseSquaredFalloff = true;
            Pt->SetSourceRadius(55.0f);
            Pt->SetSoftSourceRadius(95.0f);
            Pt->SetSourceLength(0.0f);
            Pt->SetAttenuationRadius(2550.0f);
            Pt->SetLightColor(FLinearColor(0.92f, 0.96f, 1.00f));
            Pt->SetIntensity(0.0f);
            Pt->SetVolumetricScatteringIntensity(0.0f);
            Pt->SetVisibility(false);
            Pt->RegisterComponent();
            MetroFixedTunnelLights.Add(Pt);
            MetroFixedTunnelLightPosCm.Add(TunnelPos);
        }
    }

    const float Night = FMath::Clamp(WeatherState.NightFactor, 0.0f, 1.0f);
    const float Storm = FMath::Clamp(WeatherState.StormIntensity, 0.0f, 1.0f);
    const float SunsetDim = WeatherState.bActive
        ? FMath::Clamp((WeatherState.SunPitch + 14.0f) / 10.0f, 0.0f, 0.65f)
        : 0.0f;
    const float DarkMix = FMath::Clamp(FMath::Max3(Night * 1.15f, Storm * 0.72f, SunsetDim), 0.0f, 1.0f);
    const bool bStreetOn = (DarkMix >= 0.05f);
    const float BaseStreetCd = 155000.0f * DarkMix;

    const FVector CamLoc = bCamInitialized ? CamPosCm : CarPosCm;
    const FVector CamFwd = ChaseCamera ? ChaseCamera->GetActorForwardVector().GetSafeNormal2D() : CarRenderQuat.GetForwardVector().GetSafeNormal2D();
    if (LastMetroLightsDarkMix >= 0.0f
        && FVector::DistSquared(CamLoc, LastMetroLightsCamPosCm) < (120.0 * 120.0)
        && FVector::DotProduct(CamFwd, LastMetroLightsCamFwd) > 0.9985
        && FMath::Abs(DarkMix - LastMetroLightsDarkMix) < 0.01f)
    {
        return;
    }
    LastMetroLightsCamPosCm = CamLoc;
    LastMetroLightsCamFwd = CamFwd;
    LastMetroLightsDarkMix = DarkMix;
    constexpr double InnerDistCm = 19000.0;
    constexpr double OuterDistCm = 29000.0;
    constexpr double OuterDistSq = OuterDistCm * OuterDistCm;

    auto UpdateFixedLightGroup = [&](TArray<TObjectPtr<UPointLightComponent>>& Group, const TArray<FVector>& Positions, bool& bAnyVisibleFlag, bool bEnable, float BaseCd)
    {
        if (!bEnable && !bAnyVisibleFlag)
        {
            return;
        }
        bool bAnyNow = false;
        const int32 Count = FMath::Min(Group.Num(), Positions.Num());
        for (int32 i = 0; i < Count; ++i)
        {
            UPointLightComponent* Pt = Group[i];
            if (!Pt) continue;
            if (!bEnable)
            {
                if (Pt->IsVisible()) Pt->SetVisibility(false);
                continue;
            }
            const FVector Delta = Positions[i] - CamLoc;
            const double DistSq = Delta.SizeSquared();
            if (DistSq >= OuterDistSq)
            {
                if (Pt->IsVisible()) Pt->SetVisibility(false);
                continue;
            }
            const double ForwardDot = Delta.X * CamFwd.X + Delta.Y * CamFwd.Y;
            if (ForwardDot < -5500.0)
            {
                if (Pt->IsVisible()) Pt->SetVisibility(false);
                continue;
            }
            const double Dist = FMath::Sqrt(DistSq);
            float Fade = 1.0f;
            if (Dist > InnerDistCm)
            {
                const float T = float((OuterDistCm - Dist) / (OuterDistCm - InnerDistCm));
                Fade = T * T * (3.0f - 2.0f * T);
            }
            if (ForwardDot < -2500.0)
            {
                const float BackT = float(FMath::Clamp((ForwardDot + 5500.0) / 3000.0, 0.0, 1.0));
                Fade *= BackT;
            }
            const float WantCd = BaseCd * Fade;
            if (WantCd < 200.0f)
            {
                if (Pt->IsVisible()) Pt->SetVisibility(false);
            }
            else
            {
                bAnyNow = true;
                if (!Pt->IsVisible()) Pt->SetVisibility(true);
                if (!FMath::IsNearlyEqual(Pt->Intensity, WantCd, FMath::Max(450.0f, WantCd * 0.035f)))
                {
                    Pt->SetIntensity(WantCd);
                }
            }
        }
        bAnyVisibleFlag = bAnyNow;
    };

    UpdateFixedLightGroup(MetroFixedStreetLights, MetroFixedStreetLightPosCm, bAnyMetroStreetLightVisible, bStreetOn, BaseStreetCd);
    UpdateFixedLightGroup(MetroFixedTunnelLights, MetroFixedTunnelLightPosCm, bAnyMetroTunnelLightVisible, true, 48000.0f);
}
