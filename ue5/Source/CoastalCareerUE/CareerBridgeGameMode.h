#pragma once

#include "CoreMinimal.h"
#include "GameFramework/GameModeBase.h"
#include "GameFramework/HUD.h"
#include "RenderCommandFence.h"
#include "CareerBridgeGameMode.generated.h"

class ACameraActor;
class ADirectionalLight;
class AStaticMeshActor;
class FSocket;
struct FStreamableHandle;
class FInternetAddr;
class SWidget;
class UExponentialHeightFogComponent;
class UHierarchicalInstancedStaticMeshComponent;
class UInstancedStaticMeshComponent;
class UMaterialInstanceDynamic;
class UMaterialInterface;
class UMaterialParameterCollection;
class UMaterialParameterCollectionInstance;
class UPointLightComponent;
class USceneCaptureComponent2D;
class USceneComponent;
class USkyAtmosphereComponent;
class USkyLightComponent;
class USpotLightComponent;
class UStaticMesh;
class UStaticMeshComponent;
class UTextureRenderTarget2D;
class UVolumetricCloudComponent;

enum EVehicleLamp : uint8
{
    LampTailLeft, LampTailRight, LampSignalLeft, LampSignalRight, LampHeadLeft, LampHeadRight,
    LampCenterBrake, LampReverseLeft, LampReverseRight, LampCount
};

struct FVehicleLampPatch
{
    FVector BoundsFraction = FVector::ZeroVector;
    FVector Normal = FVector::ForwardVector;
    FVector2D SizeCm = FVector2D::ZeroVector;
};

struct FVehicleLampRig
{
    UStaticMeshComponent* Patches[LampCount] = {};
    TArray<int32, TInlineAllocator<2>> TailLensSlots;
    uint8 AppliedState = MAX_uint8;
};

struct FVehicleVisualAsset
{
    FString DesignId;
    FString AssetName;
    FString BodyMeshPath;
    FString WheelMeshPaths[4];
    FVector WheelHubsCm[4] = {
        FVector(128.0, -75.0, 31.5),
        FVector(128.0, 75.0, 31.5),
        FVector(-128.0, -75.0, 31.5),
        FVector(-128.0, 75.0, 31.5),
    };
    double WheelRadiusM = 0.315;
    FVehicleLampPatch Lamps[LampCount];
};

UCLASS()
class ACareerInstances : public AActor
{
    GENERATED_BODY()
public:
    ACareerInstances();

    UPROPERTY(VisibleAnywhere)
    TObjectPtr<UHierarchicalInstancedStaticMeshComponent> Instances;
};

struct FCoastSplinePoint
{
    double StationM = 0.0;
    FVector PosCm = FVector::ZeroVector;
    double YawDeg = 0.0;
};

struct FSimPoseSample
{
    double SimTime = 0.0;
    FVector PosCm = FVector::ZeroVector;
    FVector VelCm = FVector::ZeroVector;
    FQuat Quat = FQuat::Identity;
};

enum class EAtelierScreen : uint8
{
    Home = 0,
    CareerBoard = 1,
    CareerBrief = 2,
    Garage = 3,
    Settings = 4,
    MapSelect = 5,
    EndlessHighway = 6,
    AiTraining = 7,
};

struct FSimMapItem
{
    FString Id;
    FString Name;
    FString Theme;
    FString Subtitle;
    FString UeLevel;
    FString SplineName;
    FString Track;
    FString RoadShape;
    int32 Seed = 0;
    double Distance = 900.0;
    double TileAdvanceM = 0.0;
    bool bIsEndless = false;
    FString Category;
    FString Thumb;
    FString DefaultEventId;
    bool bActive = false;
};

struct FTrafficCarState
{
    FVector WorldPosCm = FVector::ZeroVector;
    FRotator Rot = FRotator::ZeroRotator;
    double SpeedMps = 0.0;
    int32 ModelIdx = 0;
    int32 SkinIdx = 0;
    int32 TrafficId = INDEX_NONE;
    bool bSigL = false;
    bool bSigR = false;
    bool bBraking = false;
};

struct FTrafficCarActorSlot
{
    TObjectPtr<AStaticMeshActor> BodyActor = nullptr;
    TObjectPtr<UStaticMeshComponent> WheelComps[4] = { nullptr, nullptr, nullptr, nullptr };
    TArray<TObjectPtr<UMaterialInstanceDynamic>> PaintMIDs;
    FVehicleLampRig Lamps;
    uint8 SignalMask = 0;
    double SignalStartedAt = 0.0;
    int32 LastSourceModelIdx = -1;
    int32 LastTrafficId = INDEX_NONE;
    int32 AppliedSkinIdx = -1;
    double WheelRadiusM = 0.32;
    double WheelSpinDeg = 0.0;
    FVector SmoothedWorldPosCm = FVector::ZeroVector;
    FQuat SmoothedQuat = FQuat::Identity;
    bool bPoseValid = false;
    bool bVisible = false;
};

struct FEndlessTileInstance
{
    TObjectPtr<AActor> RootActor = nullptr;
    TArray<TObjectPtr<AActor>> AttachedActors;
    bool bHidden = false;
};

struct FSimEventItem
{
    FString Id;
    FString Name;
    int32 Chapter = 0;
    FString ChapterName;
    FString Kind;
    double Distance = 900.0;
    double Limit = 120.0;
    int32 Unlock = 0;
    bool bUnlocked = true;
    bool bPlayable = true;
    double Gold = 55.0;
    double Silver = 65.0;
    FString Goal;
    FString Tip;
    TArray<FString> Targets;
    int32 BestStars = 0;
    bool bHasBest = false;
    double BestSeconds = 0.0;
    FString MapId;
    FString UeLevel;
    FString MapName;
    FString MapTheme;
    FString Thumb;
};

struct FSimCarItem
{
    FString Id;
    FString Name;
    FString Category;
    FString Desc;
    int32 MassKg = 1300;
    int32 PowerKw = 170;
    FString PiLetter = TEXT("B");
    int32 PiScore = 620;
    FString Drive;
    int32 Unlock = 0;
    bool bUnlocked = true;
    bool bSelected = false;
};

struct FSimPaintItem
{
    int32 Index = 0;
    FString Name;
    FString Note;
    FLinearColor Color = FLinearColor::White;
    bool bSelected = false;
};

struct FSimPartItem
{
    FString Id;
    FString Topic;
    FString Name;
    FString Hardware;
    FString Desc;
    bool bInstalled = false;
};

struct FSimSetupGroup
{
    FString Id;
    FString Title;
    FString Help;
};

struct FSimSetupField
{
    FString Key;
    FString Group;
    FString Title;
    FString Unit;
    double Value = 0.0;
    double Stock = 0.0;
    double Low = 0.0;
    double High = 100.0;
    double Step = 1.0;
    int32 Decimals = 1;
    bool bLocked = false;
};

struct FSimResultInfo
{
    bool bValid = false;
    bool bSucceeded = false;
    int32 Stars = 0;
    double Elapsed = 0.0;
    double Distance = 0.0;
    FString Reason;
    int32 CreditsEarned = 0;
    bool bHasBest = false;
    double BestSeconds = 0.0;
    int32 BestStars = 0;
};

struct FCareerWorldCallout
{
    FVector WorldPosCm = FVector::ZeroVector;
    FString Title;
    FString Subtitle;
    FLinearColor AccentColor = FLinearColor::White;
    double DistanceAheadM = 0.0;
    bool bPrimary = false;
};

struct FAiDriverItem
{
    FString DriverId;
    FString Name;
    FString ParentId;
    int32 Generation = 1;
    FString Algo = TEXT("ppo");
    int32 HiddenDim = 96;
    FString ScenarioId = TEXT("coastal-corridor");
    FString SurfaceId = TEXT("dry");
    int32 TotalSteps = 0;
    double BestDistanceM = 0.0;
    double BestSpeedKmh = 0.0;
    int32 BestCollisions = 0;
    FString LicenseTier = TEXT("未考");
    double LicenseScore = 0.0;
    int32 GpRaces = 0;
    int32 GpWins = 0;
    TArray<FString> StyleTags;
    int32 ChallengeClearedCount = 0;
};

struct FAiChallengeItem
{
    FString Id;
    int32 Order = 1;
    FString Title;
    FString ShortTitle;
    FString Subtitle;
    FString ScenarioId;
    FString SurfaceId = TEXT("dry");
    int32 Traffic = 0;
    double TargetDistanceM = 400.0;
    double MaxSeconds = 16.0;
    double MinSpeedKmh = 0.0;
    int32 MinOvertakes = 0;
    FString DefaultInitMode = TEXT("continue");
    FString RecommendedStyle = TEXT("balanced");
    bool bBeatRule = false;
    bool bCleared = false;
};

struct FAiFleetCarState
{
    int32 SlotId = 0;
    FVector WorldPosCm = FVector::ZeroVector;
    FRotator Rot = FRotator::ZeroRotator;
    double SpeedMps = 0.0;
    double SteerDeg = 0.0;
    int32 Role = 0; // 0=候选存活(青), 1=领跑(金), 2=撞毁(红), 3=上代参考(银), 4=锦标赛实体车
    int32 SkinIdx = 0;
    FString Label;
};

struct FAiGateMarker
{
    int32 Kind = 0; // 0=历史纪录光门, 1=课题终点龙门
    FVector WorldPosCm = FVector::ZeroVector;
    double YawDeg = 0.0;
    double DistM = 0.0;
    FString Label;
};

struct FAiEvoHudState
{
    bool bActive = false;
    int32 Generation = 1;
    int32 Alive = 0;
    int32 Total = 12;
    double LeadM = 0.0;
    double RecordM = 0.0;
    double DeltaM = 0.0;
    double TargetM = 400.0;
    double SpeedMult = 2.0;
    bool bPaused = false;
    FString ChallengeId;
    FString ChallengeTitle;
    bool bChallengeCleared = false;
    FString Banner;
    int32 TotalSteps = 0;
    int32 SolverIssues = 0;
    double RecvSec = -10.0;
};

struct FAiGpStandingRow
{
    int32 Rank = 1;
    FString Name;
    int32 SkinIdx = 0;
    double DistanceM = 0.0;
    double GapM = 0.0;
    double SpeedKmh = 0.0;
    int32 Collisions = 0;
    int32 Overtakes = 0;
    bool bFinished = false;
    bool bFocused = false;
};

struct FAiRaceHudState
{
    bool bActive = false;
    bool bFinished = false;
    double ElapsedS = 0.0;
    double TargetM = 900.0;
    FString ScenarioName;
    FString FocusLabel;
    bool bAutoDirector = true;
    FString Banner;
    int32 SolverIssues = 0;
    TArray<FAiGpStandingRow> Standings;
    double RecvSec = -10.0;
};

struct FAiCoachHudState
{
    bool bActive = false;
    int32 CmdCode = 0;
    bool bInplaceTeaching = false;
    int32 BufferedFrames = 0;
    FString Intent;
    double RecvSec = -10.0;
};

struct FAiLicenseItem
{
    FString Label;
    FString ScenarioId;
    FString SurfaceId;
    int32 Traffic = 0;
    double Score = 0.0;
    double DistanceM = 0.0;
    double SpeedKmh = 0.0;
    int32 Collisions = 0;
    bool bPassed = false;
};

struct FAiScenarioRecord
{
    double BestDistanceM = -1.0;
    double BestSpeedKmh = -1.0;
    int32 BestCollisions = 0;
    double BestSafetyPct = -1.0;
    int32 BestOvertakes = 0;
};

struct FAiXrayState
{
    bool bActive = false;
    int32 ModeFlag = 0; // 1=AI驾驶, 2=人工示教/DAgger采集
    float Steer = 0.0f;
    float Accel = 0.0f;
    float SpeedKph = 0.0f;
    float AsphaltMu = 1.0f;
    float MinTtc = 99.0f;
    float FrontGaps[3] = { 180.0f, 180.0f, 180.0f };
    float RearGaps[3] = { 100.0f, 100.0f, 100.0f };
    float RewardTerms[5] = { 0.0f, 0.0f, 0.0f, 0.0f, 0.0f };
    float Curvatures[3] = { 0.0f, 0.0f, 0.0f };
    int32 DaggerFrames = 0;
    FString Label;
    FString ScenarioName;
    double RecvSec = -10.0;
};

struct FAiGhostCompareState
{
    bool bActive = false;
    float DeltaM = 0.0f;
    int32 EndedFlag = 0; // 0=行驶中, 1=已完赛, 2=已碰撞
    float EndedDistM = 0.0f;
    int32 DemoFrames = 0;
    FString Label;
    double RecvSec = -10.0;
};

struct FDynamicWeatherState
{
    bool bActive = false;
    float SeasonPhase = 0.0f;      // 0=春, 1=夏, 2=秋, 3=冬
    float RainIntensity = 0.0f;    // 0..1
    float StormIntensity = 0.0f;   // 0..1
    float SnowCoverage = 0.0f;     // 0..1
    float WindStrength = 0.2f;     // 0..1
    float LeafRate = 0.0f;         // 0..1
    int32 LeafKind = 0;            // 0=春樱, 1=夏叶, 2=秋枫, 3=冬雪
    float RoadWetness = 0.06f;     // 0..1
    float SunPitch = -35.0f;
    float SunYaw = -124.0f;
    float SunTemp = 5950.0f;
    float SunIntensity = 4300.0f;
    float SunGlow = 0.22f;
    float LightningFlash = 0.0f;   // 0..1
    float LightningAzimuth = 0.0f; // deg
    int32 LightningSeq = 0;
    int32 ChapterIndex = 0;
    float AsphaltMu = 1.0f;
    float NightFactor = 0.0f;
    bool bLocked = false;
    FString Label;
};

UCLASS()
class ACareerHud : public AHUD
{
    GENERATED_BODY()
public:
    virtual void DrawHUD() override;
};

UCLASS()
class ACareerBridgeGameMode : public AGameModeBase
{
    GENERATED_BODY()
public:
    ACareerBridgeGameMode();
    virtual void BeginPlay() override;
    virtual void EndPlay(const EEndPlayReason::Type EndPlayReason) override;
    virtual void Tick(float DeltaSeconds) override;

    FText GetShaderPrewarmStageText() const;
    uint32 GetShaderPrewarmTotal() const { return ShaderPrewarmTotal; }
    uint32 GetShaderPrewarmCompleted() const { return ShaderPrewarmCompleted; }

    // 实时快照字段（驱动驾驶 HUD 与车体）
    double CarSpeedKph = 0.0;
    int32 CarGear = 1;
    double CarRpm = 900.0;
    double CarProgressM = 0.0;
    double GoalDistanceM = 900.0;
    double RaceElapsedS = 0.0;
    int32 RacePhaseCode = 0; // 0=菜单体系, 1=倒计时, 2=驾驶中, 3=暂停, 4=结算
    int32 CountdownNumber = 3;
    double GoldTargetS = 55.0;
    double SilverTargetS = 65.0;
    bool bUseMph = false;
    int32 AssistsMask = 0x15;
    bool bLiveGameHost = false;
    bool bBridgeConnected = false;
    bool bDriverCam = false;
    int32 CameraModeIdx = 0; // 0=标准追车, 1=远景追车, 2=宽广远景, 3=驾驶舱视角
    double CameraToastExpireTime = -10.0;
    int32 LastToastSeq = 0;
    FString HudToastText;
    double HudToastExpireTime = -10.0;
    double GamepadDeadzone = 0.10;
    double GamepadSteerExponent = 1.50;
    bool bGamepadActive = false;
    bool bTelemetryRecording = false;
    int32 TelemetryFrames = 0;
    FString VehicleControllerMode = TEXT("原厂 ESC");
    bool bAiDrivingEnabled = false;
    bool bAiXrayEnabled = true;
    bool bAiDemoRecording = false;
    bool bAiDaggerCapturing = false;
    FString AiStatusLabel = TEXT("");
    int32 AiDemoBufferedFrames = 0;
    FString AiGhostLabel;
    FString AiTrainingStatus;
    FString AiTrainingPhaseLabel;
    FString AiTrainingResult;
    FString AiLastFailureSpot;
    FString AiGhostOpponent = TEXT("auto");
    FString AiLicenseTierNote;
    bool bHasAiWeakestExam = false;
    FAiLicenseItem AiWeakestExamItem;
    FString AiTrainingScenarioId = TEXT("coastal-corridor");
    FString AiTrainingScenarioName = TEXT("暮金红岩弯坡高速");
    FString AiTrainingSurfaceId = TEXT("dry");
    FString AiTrainingSurfaceName = TEXT("干爽沥青");
    FString AiHistoryScenarioId = TEXT("coastal-corridor");
    FString AiHistorySurfaceId = TEXT("dry");
    FString AiTrainingAlgo = TEXT("ppo");
    int32 AiTrainingHiddenDim = 96;
    FString AiTrainingInitMode = TEXT("continue");
    bool bAiTrainingCurriculum = false;
    int32 AiTrainingCurriculumStage = 0;
    FString AiTrainingCurriculumLabel;
    FString AiTrainingAdvice;
    FString AiTrainingDriverId;
    FString AiTrainingDriverName = TEXT("海岸一号");
    int32 AiTrainingGeneration = 1;
    FString AiTrainingLicenseTier = TEXT("未考");
    double AiTrainingLicenseScore = 0.0;
    int32 AiTrainingElapsed = 0;
    int32 AiTrainingDuration = 0;
    int32 AiTrainingPreferredDuration = 60;
    int32 AiTrainingUpdates = 0;
    int32 AiTrainingTotalSteps = 0;
    int32 AiTrainingStepsPerSec = 0;
    int32 AiTrainingCollisions = 0;
    int32 AiTrainingOvertakes = 0;
    int32 AiTrainingTrafficCount = 6;
    int32 AiTrainingRate = 1;
    int32 AiTrainingExplore = 1;
    bool bAiTrainingUseDemos = false;
    FString AiTrainingRewardPreset = TEXT("balanced");
    float AiTrainingRewardWeights[5] = { 1.0f, 1.0f, 1.0f, 1.0f, 1.0f };
    bool bAiTrainingStateSynced = false;
    int32 AiTrainingDemoCount = 0;
    int32 AiTrainingDaggerCount = 0;
    TMap<FString, int32> AiScenarioDemoCounts;
    int32 GetUsableDemoCountForScenario(const FString& ScenarioId) const
    {
        if (const int32* Found = AiScenarioDemoCounts.Find(ScenarioId)) return *Found;
        return AiTrainingDemoCount + AiTrainingDaggerCount;
    }
    bool bAiTrainingTrial = false;
    double AiTrainingBaselineM = -1.0;
    double AiTrainingBestM = -1.0;
    double AiTrainingBaselineSpeedKmh = -1.0;
    double AiTrainingBestSpeedKmh = -1.0;
    double AiTrainingBestSafetyPct = -1.0;
    TArray<float> AiTrainingPoints;
    TArray<float> AiTrainingSpeedPoints;
    TArray<float> AiTrainingSafetyPoints;
    TArray<float> AiTrainingRewardPoints;
    TArray<bool> AiTrainingPointAccepted;
    int32 AiFailCollision = 0;
    int32 AiFailOffroad = 0;
    int32 AiFailStalled = 0;
    int32 AiFailFinished = 0;
    int32 AiFailTimeLimit = 0;
    int32 AiRadar[5] = { 0, 0, 0, 0, 0 };
    TArray<FAiDriverItem> AiRoster;
    TArray<FAiLicenseItem> AiLicenseItems;
    TMap<FString, FAiScenarioRecord> AiScenarioRecords;
    const FAiScenarioRecord* FindAiScenarioRecord(const FString& ScenarioId, const FString& SurfaceId) const
    {
        return AiScenarioRecords.Find(FString::Printf(TEXT("%s/%s"), *ScenarioId, *SurfaceId));
    }
    FAiXrayState AiXray;
    FAiGhostCompareState AiGhostCompare;
    FDynamicWeatherState WeatherState;
    TArray<FAiChallengeItem> AiChallenges;
    TArray<FString> AiDriverStyleTags;
    int32 AiChallengeClearedCount = 0;
    int32 AiChallengeTotalCount = 6;
    int32 AiDriverGpRaces = 0;
    int32 AiDriverGpWins = 0;
    int32 AiDriverGpPodiums = 0;
    FString AiArenaMode = TEXT("normal");
    int32 AiCoachCmd = 0;
    bool bAiInplaceTeaching = false;
    FAiEvoHudState AiEvoHud;
    FAiRaceHudState AiRaceHud;
    FAiCoachHudState AiCoachHud;
    bool IsDynamicWeatherActive() const { return WeatherState.bActive || true; }
    void CycleDynamicWeatherChapter();
    void ToggleDynamicWeatherLock();
    void SetDynamicWeatherMode(const FString& Mode, int32 ChapterIdx = -1, bool bInstant = true);
    FString WeatherMode = TEXT("auto");
    int32 WeatherChapterPref = 0;
    int32 HeadlightMode = 0;       // 0=自动, 1=常亮, 2=关闭
    bool bHeadlightsLit = false;   // 当前车灯实际亮起状态
    void CycleHeadlightMode();
    FString GetHeadlightStatusLabel() const;
    FString GetHeadlightShortLabel() const;
    float GetWeatherSwitchPulse() const;
    bool IsAiXrayFresh() const;
    bool IsAiGhostCompareFresh() const;
    bool IsAiEvoFresh() const;
    bool IsAiRaceFresh() const;
    bool IsAiCoachFresh() const;
    bool IsAiTrainingBusy() const { return AiTrainingStatus == TEXT("running") || AiTrainingStatus == TEXT("stopping"); }
    void OpenAiTraining();
    void LaunchAiTrialOnScenario(const FString& ScenarioId, const FString& SurfaceId, int32 TrafficCount, const FString& ChallengeId = TEXT(""));
    void LaunchAiLiveEvolution(const FString& ChallengeId, const FString& ScenarioId, const FString& SurfaceId,
        const FString& StylePreset, const FString& InitMode, int32 TrafficCount);
    void LaunchAiGrandPrix(const FString& ScenarioId, const FString& SurfaceId);
    void LaunchAiRival1v1(const FString& ScenarioId, const FString& SurfaceId);
    FString MapIdForAiScenario(const FString& ScenarioId) const;
    bool bHudHintsManualOverride = false;
    bool bHudHintsVisible = true;
    float HudHintsOpacity = 1.0f;
    bool bShowHudInShot = false;
    int32 UiShotTab = -1;
    double ShotStation = -1.0;

    // 视图模型
    FString RunMode = TEXT("career");
    FString ActiveEventId = TEXT("coast-first-drive");
    FString EventKind = TEXT("sprint");
    FString EventName = TEXT("海岸初驶");
    FString EventGoal = TEXT("在樱风初晴的海滨长廊冲过 600 m 终点");
    FString EventTip = TEXT("平稳给油提速，沿三车道海滨长廊顺着弯势保持流畅走线。");
    TArray<FVector2D> ActiveEventGates;
    double ActiveGateHalfWidthM = 2.6;
    double CareerStartProgressM = 8.0;
    int32 CareerGateMask = 0;
    double CareerParkingSignedErrM = -9999.0;
    float CareerStoppingPct = 0.0f;
    int32 EventBestStars = 0;
    bool bHasEventBest = false;
    double EventBestSeconds = 0.0;
    int32 TotalCareerStars = 0;
    int32 TotalCareerCredits = 0;
    FString RecommendedEventId = TEXT("coast-first-drive");
    FString RecommendedEventName = TEXT("海岸初驶");

    FString ActiveCarId = TEXT("gr86-2022-premium-6mt");
    FString ActiveCarName = TEXT("GR86 Premium");
    FString ActiveCarCategory = TEXT("跑车 / 后轮驱动");
    FString ActiveCarDrive = TEXT("后轮驱动 RWD");
    FString ActiveCarPiLetter = TEXT("B");
    int32 ActiveCarPiScore = 620;
    int32 ActiveCarMassKg = 1275;
    int32 ActiveCarPowerKw = 170;
    int32 ActiveCarTorqueNm = 250;
    float StatPower = 0.62f;
    float StatPw = 0.60f;
    float StatLight = 0.55f;
    float StatBrake = 0.68f;
    double FrontStiffnessKn = 55.0;
    double RearStiffnessKn = 60.0;
    int32 FrontBrakePct = 62;
    int32 BrakeTorqueNm = 3200;
    double SpringKn = 28.0;
    int32 WheelRadiusMm = 316;
    int32 ActivePaintIndex = 0;
    FString ActivePaintName = TEXT("日落橙");
    bool bCanRestoreStock = false;
    bool bVehicleModified = false;
    FString SelectedSetupGroup = TEXT("engine");

    FString DrivingModeStr = TEXT("game");
    bool bAbsEnabled = true;
    bool bTcsEnabled = true;
    bool bEscEnabled = true;
    int32 BaseFovDeg = 68;
    bool bDynamicFov = true;
    int32 MasterVolume = 100;
    int32 EffectsVolume = 100;
    int32 EngineVolume = 100;
    int32 MusicVolume = 55;
    int32 UiVolume = 100;
    int32 RadioStation = 1;
    FString RadioName = TEXT("海岸 FM · Bossa Antigua");
    FString RadioStationName = TEXT("海岸 FM");
    FString RadioTrackTitle = TEXT("Bossa Antigua");
    FString RadioTrackAuthor = TEXT("Kevin MacLeod");
    FString RadioTrackPos = TEXT("1/4");
    FString RadioTagline = TEXT("阳光海风 · Bossa Nova 与热带律动");
    FString SceneMusicLabel = TEXT("海岸主页 · Home Coast");
    FString LastSyncedMusicContext;
    bool bAudioMuted = false;

    // 本机实时画面设置
    int32 WindowModeIdx = 0; // 0=窗口, 1=无边框全屏, 2=独占全屏
    int32 ResolutionIdx = 1;
    FIntPoint GetDisplayResolution() const;
    int32 QualityPresetIdx = 1; // 0=流畅, 1=均衡, 2=高画质
    int32 ScreenPctIdx = 2;  // 0=75%, 1=85%, 2=100%
    int32 FpsLimitIdx = 2;   // 0=60, 1=90, 2=120, 3=不限

    FString StatusNotice;
    FString ActiveMapId = TEXT("coastal-corridor");
    FString ActiveUeLevel = TEXT("/Game/Maps/FourSeasons/FourSeasons");
    FString ActiveSplineName = TEXT("FourSeasons");
    FString ActiveMapName = TEXT("海滨山海长廊");
    FString ActiveMapTheme = TEXT("山海高速 · 全景视野");
    FString SelectedMapId = TEXT("coastal-corridor");
    FString SelectedEndlessMapId = TEXT("coastal-corridor");
    FString TrafficDensity = TEXT("normal"); // "light" | "normal" | "busy"
    bool bEndlessChallenge = false;
    double EndlessDistanceM = 0.0;
    int32 EndlessCollisions = 0;
    TArray<FSimMapItem> MapCatalog;
    TArray<FSimEventItem> CareerEvents;
    TArray<FSimCarItem> GarageCars;
    TArray<FSimPaintItem> PaintList;
    TArray<FSimPartItem> TuningParts;
    TArray<FSimSetupGroup> SetupGroups;
    TArray<FSimSetupField> SetupFields;
    FSimResultInfo LastResult;

    // 页面导航与交互状态
    EAtelierScreen CurrentScreen = EAtelierScreen::Home;
    EAtelierScreen GarageReturnScreen = EAtelierScreen::Home;
    bool bSettingsFromPause = false;
    bool bLaunchingRun = false;
    bool bLevelTransitioning = false;
    double LaunchRequestTime = 0.0;

    int32 HomeSelectedCard = 0;       // 0=生涯赛事, 1=无限高速, 2=自由探索
    int32 BoardChapter = 1;           // 0=初次上路, 1=俱乐部挑战, 2=海岸杯
    FString SelectedEventId = TEXT("coast-first-drive");
    int32 GarageSubTab = 0;           // 0=我的车辆, 1=车身颜色, 2=改装套件, 3=专业调校
    int32 SettingsCategory = 0;       // 0=画面, 1=声音, 2=驾驶辅助, 3=镜头与界面
    FString SettingsDetailTitle = TEXT("显示模式");
    FString SettingsDetailBody = TEXT("在窗口、无边框全屏或独占全屏之间切换。无边框全屏兼顾切屏便捷与沉浸感。");
    FString SettingsDetailMeta = TEXT("默认：窗口模式  ·  立即生效");
    double ManualOrbitDeg = 0.0;
    double GaragePitchDeg = 13.5;
    double GarageOrbitDistCm = 660.0;
    int32 GarageHoldOrbitDir = 0;
    uint32 StateRevision = 0;

    // 导航与交互 API
    void NavigateTo(EAtelierScreen NextScreen, bool bFromPause = false);
    void OpenGarageFrom(EAtelierScreen ReturnTarget);
    void NavigateBack();
    void SyncBoardChapterToSelectedEvent();
    void ResetSettingsDetailForCategory();
    void ActivateHomeCard(int32 CardIdx);
    void StartRunSafe(const FString& Op);
    void StartRunJsonSafe(const FString& JsonBody);
    void SwitchToLevel(
        const FString& TargetLevel,
        const FString& MapId,
        const FString& EventId,
        const FString& Mode,
        bool bAutoStart,
        const FString& ScreenName = TEXT("Home"),
        const FString& InTrafficDensity = TEXT(""));
    void StartCareerEvent(const FString& EventId);
    void StartFreeDriveOnMap(const FString& MapId);
    void StartEndlessHighway(const FString& MapId, const FString& Density, bool bChallenge);
    void SetTrafficDensityPreference(const FString& Density);
    void PreviewMapScene(const FString& MapId);
    bool IsOnUeLevel(const FString& TargetLevel) const;
    FString CurrentUeLevelShortName() const;
    const FSimMapItem* FindMapById(const FString& MapId) const;
    const FSimMapItem* FindMapByLevel(const FString& LevelPathOrName) const;
    void OrbitGarageCamera(double DeltaDeg, bool bPlayCue = true);
    void DragGarageCamera(double DeltaYawDeg, double DeltaPitchDeg);
    void ZoomGarageCamera(double DeltaCm);
    void SetGarageHoldOrbit(int32 Dir);
    void ResetGarageCamera();
    void StepWindowMode(int32 Delta);
    void StepResolution(int32 Delta);
    void StepQualityPreset(int32 Delta);
    void StepScreenPercentage(int32 Delta);
    void StepFpsLimit(int32 Delta);
    void StepBaseFov(int32 Delta);
    void ToggleDynamicFov();
    void CycleCameraMode(int32 Delta = 1);
    FString GetCameraModeLabel() const;
    void AdjustGamepadDeadzone(int32 Delta);
    void AdjustGamepadSteerExponent(int32 Delta);
    bool IsCameraToastVisible() const { return Elapsed < CameraToastExpireTime; }
    bool IsHudToastVisible() const { return !HudToastText.IsEmpty() && Elapsed < HudToastExpireTime; }
    FString GetHudToastText() const { return HudToastText; }
    bool IsHighwayHud() const { return RunMode == TEXT("endless") || RunMode == TEXT("distance_challenge"); }
    bool IsEndlessTilesActive() const { return bEndlessTilesActive; }
    bool IsClosedLoopMap() const { return ActiveMapId == TEXT("mountain-touge") || ActiveMapId == TEXT("metro-interchange") || ActiveMapId == TEXT("coastal-loop"); }
    double GetHudTime() const { return Elapsed; }
    FVector GetHudCarWorldPosition() const { return CarPosCm + FVector(CellShiftCm, 0.0, 0.0); }
    double GetHudCarYaw() const { return CarRot.Yaw; }
    double GetHudRoadStation() const;
    double GetHudFinishStation() const;
    float GetHudThrottle() const { return SimThrottle; }
    float GetHudBrake() const { return SimBrake; }
    const TArray<FCoastSplinePoint>& GetHudSplinePoints() const { return SplinePts; }
    const TArray<FTrafficCarState>& GetHudTrafficStates() const { return LatestTrafficStates; }
    int32 GetCareerGateState(int32 Index) const;
    int32 GetCareerGatesPassedCount() const;
    int32 GetCareerGatesTotalCount() const { return ActiveEventGates.Num(); }
    const TArray<FCareerWorldCallout>& GetCareerWorldCallouts() const { return CareerWorldCallouts; }
    bool ProjectWorldToViewportNorm(const FVector& WorldPosCm, float AspectRatio, FVector2f& OutNormXY) const;
    FCoastSplinePoint SampleEndlessAnalytical(double StationM, double LateralM) const;
    FCoastSplinePoint SampleSpline(double StationM, double LateralM) const;
    void ApplyGraphicsSettings();
    const FSimEventItem* FindEventById(const FString& EventId) const;
    bool IsPartInstalled(const FString& PartId) const;
    const FSimSetupGroup* FindSetupGroup(const FString& GroupId) const;
    const FSimSetupField* FindSetupField(const FString& Key) const;
    void StepSetupField(const FString& Key, int32 Dir);
    FString GarageReturnLabel() const;

    void SendSimpleCommand(const FString& Op);
    void SendJsonCommand(const FString& JsonBody);
    void RequestQuitGame();

private:
    UPROPERTY()
    TObjectPtr<AStaticMeshActor> PlayerCar;

    UPROPERTY()
    TObjectPtr<UStaticMeshComponent> WheelComps[4];

    UPROPERTY()
    TObjectPtr<UStaticMesh> CockpitShellMesh;

    UPROPERTY()
    TObjectPtr<UStaticMesh> CockpitSteeringWheelMesh;

    UPROPERTY()
    TObjectPtr<UStaticMesh> CockpitNeedleMesh;

    UPROPERTY()
    TObjectPtr<USceneComponent> CockpitRoot;

    UPROPERTY()
    TObjectPtr<UStaticMeshComponent> CockpitShellComp;

    UPROPERTY()
    TObjectPtr<USceneComponent> CockpitWheelAnchor;

    UPROPERTY()
    TObjectPtr<UStaticMeshComponent> CockpitWheelComp;

    UPROPERTY()
    TObjectPtr<USceneComponent> CockpitSpeedAnchor;

    UPROPERTY()
    TObjectPtr<UStaticMeshComponent> CockpitSpeedNeedleComp;

    UPROPERTY()
    TObjectPtr<USceneComponent> CockpitRpmAnchor;

    UPROPERTY()
    TObjectPtr<UStaticMeshComponent> CockpitRpmNeedleComp;

    UPROPERTY()
    TObjectPtr<UPointLightComponent> CockpitFillLight;

    static constexpr int32 CockpitShiftLightCount = 5;

    UPROPERTY()
    TObjectPtr<UStaticMeshComponent> CockpitShiftLightComps[CockpitShiftLightCount];

    UPROPERTY()
    TObjectPtr<UMaterialInstanceDynamic> CockpitShiftLightMIDs[CockpitShiftLightCount];

    FLinearColor CockpitShiftLightColors[CockpitShiftLightCount];
    bool bCockpitVisible = false;
    double SmoothedNeedleSpeedKph = 0.0;
    double SmoothedNeedleRpm = 900.0;

    UPROPERTY()
    TArray<TObjectPtr<UMaterialInstanceDynamic>> CarPaintMIDs;

    UPROPERTY()
    TMap<FString, TObjectPtr<UStaticMesh>> LoadedMeshCache;

    UPROPERTY()
    TObjectPtr<UStaticMesh> LampPlane;

    UPROPERTY()
    TObjectPtr<UStaticMesh> MarkerCubeMesh;

    UPROPERTY()
    TObjectPtr<UStaticMesh> MarkerCylinderMesh;

    UPROPERTY()
    TObjectPtr<UMaterialInterface> MarkerBaseMat;

    UPROPERTY()
    TObjectPtr<AActor> CareerMarkerRoot;

    UPROPERTY()
    TArray<TObjectPtr<UStaticMeshComponent>> CareerMarkerComps;

    UPROPERTY()
    TArray<TObjectPtr<UMaterialInstanceDynamic>> CareerMarkerMIDs;

    struct FCareerMarkerSlotCache
    {
        FVector LocCm = FVector::ZeroVector;
        FRotator Rot = FRotator::ZeroRotator;
        FVector Scale = FVector::ZeroVector;
        FLinearColor Color = FLinearColor(-1.f, -1.f, -1.f, -1.f);
        FLinearColor BaseTint = FLinearColor(-1.f, -1.f, -1.f, -1.f);
        float Gain = -1.0f;
        bool bValid = false;
    };
    TArray<FCareerMarkerSlotCache> CareerMarkerCache;

    TArray<FCareerWorldCallout> CareerWorldCallouts;

    UPROPERTY()
    TArray<TObjectPtr<UMaterialInstanceDynamic>> LampMaterials;

    UPROPERTY()
    TObjectPtr<UPointLightComponent> BrakeRoadLight;

    UPROPERTY()
    TObjectPtr<USpotLightComponent> HeadRoadLight;

    UPROPERTY()
    TObjectPtr<USpotLightComponent> HeadRoadLightRight;

    UPROPERTY()
    TObjectPtr<USpotLightComponent> HeadRoadFillLight;

    // 独立 NPC 自动车灯材质与近距 4 辆 NPC 车真实前照光束池（不受玩家手动关灯影响，夜间/暴雨/隧道自动点亮）
    UPROPERTY()
    TObjectPtr<UMaterialInstanceDynamic> NpcHeadLampMat;

    UPROPERTY()
    TObjectPtr<UMaterialInstanceDynamic> NpcTailLampMat;

    static constexpr int32 MAX_NPC_HEAD_LIGHTS = 4;
    UPROPERTY()
    TObjectPtr<AActor> DynamicLightPoolRoot;

    UPROPERTY()
    TArray<TObjectPtr<USpotLightComponent>> NpcHeadLights;
    float NpcHeadLightAppliedCd[MAX_NPC_HEAD_LIGHTS] = { -1.f, -1.f, -1.f, -1.f };
    int8 NpcHeadLightAppliedTone[MAX_NPC_HEAD_LIGHTS] = { -1, -1, -1, -1 };

    // 都会全线固定真实物理路灯与隧道顶灯群（永久锚定在每盏灯头正下方，缓存坐标避免每帧查询）
    UPROPERTY()
    TObjectPtr<AActor> MetroFixedLightsRoot;

    UPROPERTY()
    TArray<TObjectPtr<UPointLightComponent>> MetroFixedStreetLights;
    TArray<FVector> MetroFixedStreetLightPosCm;

    UPROPERTY()
    TArray<TObjectPtr<UPointLightComponent>> MetroFixedTunnelLights;
    TArray<FVector> MetroFixedTunnelLightPosCm;

    bool bAnyMetroStreetLightVisible = false;
    bool bAnyMetroTunnelLightVisible = false;
    float AppliedMetroStreetLightMix = -1.0f;
    FVector LastMetroLightsCamPosCm = FVector(1e9, 1e9, 1e9);
    FVector LastMetroLightsCamFwd = FVector::ZeroVector;
    float LastMetroLightsDarkMix = -1.0f;
    bool bWeatherFxRootVisible = false;
    float LastAppliedCamExp = -999.0f;
    float LastAppliedCamBloom = -999.0f;
    float LastAppliedCamBloomThresh = -999.0f;

    // UDP 控制包按状态变更即时发送 + 低频心跳（零输入延迟，减少 4x-10x 宿主唤醒）
    int32 LastSentKeysMask = -1;
    bool bLastSentAnalog = false;
    double LastSentAnalogThrottle = -1.0;
    double LastSentAnalogBrake = -1.0;
    double LastSentAnalogSteer = -9.0;
    double LastSentCtrlTimeSec = -10.0;

    // 窗口失焦或最小化时自动限帧至 20 FPS 降低后台 GPU/CPU 功耗与发热
    bool bBackgroundThrottled = false;
    float CachedUserFpsLimit = 120.0f;

    bool bAppliedHeadlightVisible = false;
    bool bAppliedHeadlightStorm = false;
    float AppliedHeadlightGain = -1.0f;
    float AppliedNpcHeadGain = -1.0f;
    float AppliedNpcTailGain = -1.0f;

    FVehicleLampRig PlayerLamps;
    TMap<FString, FVehicleVisualAsset> VehicleCatalog;
    FString LoadedCarId;
    FString ForcedShotCarId;
    double ActiveWheelRadiusM = 0.315;
    double WheelSpinDeg = 0.0;
    double SmoothedSteerDeg = 0.0;
    double SignedSpeedMps = 0.0;
    double FrontSteerDegTarget = 0.0;
    float SimImpactIntensity = 0.0f;
    float SimTireSlip = 0.0f;
    float SimLatG = 0.0f;
    float SimLongG = 0.0f;
    float SimThrottle = 0.0f;
    float SimBrake = 0.0f;

    UPROPERTY()
    TObjectPtr<ACameraActor> ChaseCamera;

    UPROPERTY()
    TObjectPtr<UMaterialParameterCollection> AtmosphereMPC;

    UPROPERTY()
    TObjectPtr<UMaterialParameterCollectionInstance> AtmosphereMPCInstance;

    int32 AtmosphereBlendableIndex = INDEX_NONE;
    bool bAtmosphereParametersWritten = false;
    float LastAtmosphereScalars[7] = {};
    FLinearColor LastAtmosphereVectors[4] = {};

    UPROPERTY()
    TObjectPtr<UMaterialInterface> AtmospherePostProcessMat;

    UPROPERTY()
    TObjectPtr<UMaterialInterface> FourSeasonsPostProcessMat;

    UPROPERTY()
    TObjectPtr<UStaticMesh> FourSeasonsLeafMesh;

    UPROPERTY()
    TObjectPtr<UStaticMesh> FourSeasonsRainMesh;

    UPROPERTY()
    TObjectPtr<UStaticMesh> FourSeasonsBoltMesh;

    UPROPERTY()
    TObjectPtr<UStaticMesh> FourSeasonsSprayMesh;

    UPROPERTY()
    TObjectPtr<ADirectionalLight> ActiveSunLight;

    TWeakObjectPtr<USkyAtmosphereComponent> ActiveSkyAtmosphere;
    TWeakObjectPtr<UExponentialHeightFogComponent> ActiveHeightFog;
    TWeakObjectPtr<UVolumetricCloudComponent> ActiveVolumetricCloud;

    UPROPERTY(Transient)
    TObjectPtr<UMaterialInstanceDynamic> ActiveVolumetricCloudMID;

    float CloudPlanetOffsetKm = 0.0f;

    TArray<TPair<TWeakObjectPtr<USkyLightComponent>, float>> CalibratedSkyLights;

    // 四季山海长廊 3D 落叶/花瓣/雪花、倾盆斜雨与多分支电弧闪电渲染池
    struct FWeatherParticle
    {
        FVector LocalOffsetCm = FVector::ZeroVector;
        FVector VelCm = FVector::ZeroVector;
        FRotator Rot = FRotator::ZeroRotator;
        FVector SpinDeg = FVector::ZeroVector;
        float Phase = 0.0f;
        float Scale = 1.0f;
    };

    UPROPERTY(Transient)
    TObjectPtr<AActor> WeatherFxRoot;

    UPROPERTY(Transient)
    TObjectPtr<UInstancedStaticMeshComponent> WeatherLeafISM;

    UPROPERTY(Transient)
    TObjectPtr<UInstancedStaticMeshComponent> WeatherRainISM;

    UPROPERTY(Transient)
    TObjectPtr<UInstancedStaticMeshComponent> WeatherBoltISM;

    UPROPERTY(Transient)
    TObjectPtr<UInstancedStaticMeshComponent> WeatherSprayISM;

    TArray<FWeatherParticle> LeafParticles;
    TArray<FWeatherParticle> RainParticles;
    TArray<FWeatherParticle> SprayParticles;
    TArray<FTransform> LightningBoltTransforms;
    TArray<FTransform> LeafXformScratch;
    TArray<FTransform> RainXformScratch;
    TArray<FTransform> BoltXformScratch;
    TArray<FTransform> SprayXformScratch;
    bool bWeatherLeafVisible = false;
    bool bWeatherRainVisible = false;
    bool bWeatherBoltVisible = false;
    bool bWeatherSprayVisible = false;
    int32 LastActiveLeaves = 0;
    int32 LastActiveRain = 0;
    bool bCachedIsTougeMap = false;
    bool bCachedIsMetroMap = false;
    bool bAppliedSunCastShadow = true;
    bool bAnyTrafficVisible = false;
    bool bAnyAiFleetVisible = false;
    bool bAnyCareerMarkerVisible = false;
    bool bAnyAdsDebugVisible = false;
    int32 RenderedLightningSeq = 0;
    float LastCloudStorm = -1.0f;
    float LastCloudBottomKm = -1.0f;
    float LastCloudHeightKm = -1.0f;
    float LastCloudCoverage = -99.0f;
    float LastCloudDensity = -1.0f;
    float LastCloudFlash = -1.0f;
    float LastSunRotPitch = 999.0f;
    float LastSunRotYaw = 999.0f;
    float LastSunAppliedIntensity = -1.0f;
    float LastSunAppliedTemp = -1.0f;
    float LastWeatherAppliedAtmoStorm = -1.0f;
    float LastWeatherAppliedAtmoSunset = -1.0f;
    float LastWeatherAppliedAtmoSnow = -1.0f;
    float LastWeatherAppliedAtmoFlash = -1.0f;
    float LastWeatherAppliedAtmoNight = -1.0f;
    float LastWeatherAppliedAtmoSeason = -1.0f;
    float LastWeatherAppliedRoadWetness = -1.0f;
    FLinearColor LastWeatherAppliedSunGlowCol = FLinearColor(-1.f, -1.f, -1.f, -1.f);
    FLinearColor LastWeatherAppliedPuddleTint = FLinearColor(-1.f, -1.f, -1.f, -1.f);
    double LastWeatherSkyRecaptureSec = -10.0;
    float LastWeatherRecaptureStorm = -1.0f;
    float LastWeatherRecapturePitch = 999.0f;
    int32 RequestedWeatherChapter = -1;
    bool bRequestedWeatherLightning = false;
    bool bAppliedRequestedWeather = false;
    float LastWeatherScalars[11] = { -1.f, -1.f, -1.f, -1.f, -1.f, -1.f, -1.f, -1.f, -1.f, -1.f, -1.f };
    double WeatherWindPhase = 0.0;
    float LastWeatherWorldOriginShiftM = -99999.0f;
    double WeatherSwitchPulseTime = -10.0;
    int32 LastDynamicIslandChapter = -1;

    float ActiveRoadWetness = 0.60f;
    float ActiveSunGlowBase = 0.22f;
    FLinearColor ActiveSunGlowColor = FLinearColor(1.0f, 0.90f, 0.72f, 1.0f);
    FLinearColor ActivePuddleSkyTint = FLinearColor(0.48f, 0.70f, 0.94f, 1.0f);
    float SmoothedSpeedNorm = 0.0f;
    float SmoothedBrakeGlow = 0.0f;
    float BrakeLampHalfWidthCm = 66.0f;
    double DriveShotTargetKph = -1.0;
    double DriveShotBrakeSeconds = 0.0;
    bool bDriveShotWaitSignals = false;

    TSharedPtr<SWidget> AtelierHudWidget;
    TSharedPtr<SWidget> AtelierScreensWidget;

    enum class EShaderPrewarmStage : uint8 { FileCache, Assets, Async };
    EShaderPrewarmStage ShaderPrewarmStage = EShaderPrewarmStage::FileCache;
    TSharedPtr<SWidget> ShaderPrewarmWidget;
    TArray<FSoftObjectPath> ShaderPrewarmAssets;
    TSharedPtr<FStreamableHandle> ShaderPrewarmLoad;
    UPROPERTY(Transient)
    TArray<TObjectPtr<UMaterialInterface>> ShaderPrewarmMaterials;
    UPROPERTY(Transient)
    TObjectPtr<UStaticMeshComponent> ShaderPrewarmMesh;
    FGraphEventArray ShaderMaterialPrecacheEvents;
    FRenderCommandFence ShaderPrewarmFence;
    FString ShaderBuildStamp;
    FString ShaderGpuAdapter;
    FString ShaderDriverVersion;
    double ShaderPrewarmStartSec = 0.0;
    uint32 ShaderPrewarmTotal = 0;
    uint32 ShaderPrewarmCompleted = 0;
    int32 ShaderAssetsWarmed = 0;
    int32 ShaderAssetIndex = 0;
    int32 ShaderQuietFrames = 0;
    bool bShaderPrewarmActive = false;
    bool bShaderCacheValid = false;
    bool bShaderPrewarmMissingAssets = false;
    bool bShaderPrewarmScreenshot = false;
    bool bPreviousViewportIgnoreInput = false;
    bool bPrewarmOnly = false;
    bool bRecordPsoTour = false;
    TArray<FString> PsoTourVehicles;
    int32 PsoTourView = INDEX_NONE;
    int32 PsoTourViewFrames = 0;
    double PsoTourViewElapsed = 0.0;

    TArray<FCoastSplinePoint> SplinePts;
    FSocket* UdpSocket = nullptr;
    TSharedPtr<FInternetAddr> PythonAddr;
    TSharedPtr<FInternetAddr> UdpSenderAddr;
    TArray<uint8> UdpRecvBuf;
    TArray<TCHAR> UdpNumericText;
    int32 LocalUdpPort = 0;

    void* SimProcessHandle = nullptr;
    void* SimJobHandle = nullptr;

    FVector CarPosCm = FVector::ZeroVector;
    FRotator CarRot = FRotator::ZeroRotator;
    FVector SimTargetPosCm = FVector::ZeroVector;
    FVector SimTargetVelCm = FVector::ZeroVector;
    FQuat SimTargetQuat = FQuat::Identity;
    FQuat CarRenderQuat = FQuat::Identity;
    double SimSnapRecvTime = -1.0;
    double LatestSimTime = -1.0;
    double RenderSimTime = -1.0;
    TArray<FSimPoseSample> PoseRing;
    double SmoothedCamYawDeg = 0.0;
    double RearViewBlend = 0.0;
    bool bRearViewHeld = false;
    bool bCarPoseInitialized = false;
    bool bForceSnapPose = true;
    FVector CamPosCm = FVector::ZeroVector;
    FVector CamLookCm = FVector::ZeroVector;
    bool bCamInitialized = false;
    bool bPendingCameraCutThisFrame = false;
    bool bTileRebasedThisFrame = false;
    int32 LastDrivingCameraMode = INDEX_NONE;
    double SmoothedCamZ = 0.0;
    double SmoothedCockpitPitch = 0.0;
    double SmoothedCockpitRoll = 0.0;
    FLinearColor CurrentPaintColor = FLinearColor(0.04f, 0.36f, 0.90f, 1.0f);
    bool bPaintDirty = false;
    bool bWindowTitleSet = false;
    bool bMenuMouseActive = false;
    bool bWindowModeSynced = false;
    FString LastStateJson;

    double LastSnapshotTime = -10.0;
    double Elapsed = 0.0;
    double MenuOrbitAngle = 0.0;
    double SmoothOrbitDeg = 0.0;
    double SmoothGaragePitchDeg = 13.5;
    double SmoothGarageDistCm = 660.0;
    FString ShotTag = TEXT("view");
    FString UiShotScreen;
    double DriveShotSeconds = -1.0;
    double DriveShotStartSec = -1.0;
    struct FPerfFrameSample
    {
        int32 FrameNumber = 0;
        double BenchElapsed = 0.0;
        double FrameMs = 0.0;
        double GameThreadMs = 0.0;
        double RenderThreadMs = 0.0;
        double GpuMs = 0.0;
        double SpeedKph = 0.0;
        int32 TileCrossings = 0;
        int32 TrafficRecycles = 0;
    };

    bool bPerfBench = false;
#if !UE_BUILD_SHIPPING
    bool bPerfProfileGpuPending = false;
#endif
    bool bPerfEndless = false;
    FString PerfTag = TEXT("run");
    bool bPerfStartedRun = false;
    bool bPerfShotTaken = false;
    bool bPerfSampleFinished = false;
    FIntPoint PerfRequestedSize = FIntPoint::ZeroValue;
    FIntPoint PerfStartViewportSize = FIntPoint::ZeroValue;
    int32 PerfViewportMismatchFrames = 0;
    double PerfDriveStartSec = -1.0;
    double PerfSampleStartSec = -1.0;
    double PerfLastTickSec = -1.0;
    double PerfStartProgressM = 0.0;
    double PerfStartSpeedKph = 0.0;
    double PerfStartSimTime = -1.0;
    double PerfStartSimCpuSeconds = -1.0;
    double PerfSimCpuCorePercent = -1.0;
    double PerfSimStepHz = -1.0;
    int64 PerfStartCell = 0;
    int32 PerfTileCrossingsThisTick = 0;
    int32 PerfTrafficRecyclesThisTick = 0;
    int32 PerfWarmupTrafficRecycles = 0;
    int32 PerfTrafficSpawns = 0;
    int32 PerfScreenPct = 100;
    int32 PerfTargetLane = 1;
    int32 PerfEndlessKeysMask = 0;
    int32 PerfWarmupTrafficSpawns = 0;
    int32 PerfPeakTrafficCars = 0;
    TArray<FPerfFrameSample> PerfSamples;
    int32 ActionSeq = 0;
    int32 CmdSeq = 0;

    // 跨关卡启动意图与同步状态
    FString LaunchMapId;
    FString LaunchEventId;
    FString LaunchRunMode;
    FString LaunchTrafficDensity;
    bool bPendingAutoStart = false;
    bool bInitialStateReceived = false;

    // 无限高速滑窗瓦片池与重锚定状态
    bool bEndlessTilesActive = false;
    bool bEndlessAmberMode = false;
    double TileAdvanceM = 0.0;
    int64 TileSeed = 0;
    int64 CurrentBaseCell = 0;
    double CellShiftCm = 0.0;
    TArray<FEndlessTileInstance> MorningTilePool;
    TArray<FEndlessTileInstance> AmberTilePools[4]; // 0=LU, 1=LD, 2=RU, 3=RD
    TArray<double> AmberYTable;

    // 120 Hz AI 交通车渲染池（最多 18 辆）
    static constexpr int32 MAX_TRAFFIC_CARS = 18;
    TArray<FTrafficCarState> LatestTrafficStates;
    FTrafficCarActorSlot TrafficPool[MAX_TRAFFIC_CARS];

    // 3D 同屏群车演化 / 6 车 AI 锦标赛 / 1v1 宿敌渲染池（最多 16 辆）
    static constexpr int32 MAX_AI_FLEET_CARS = 16;
    TArray<FAiFleetCarState> LatestAiFleetStates;
    FTrafficCarActorSlot AiFleetPool[MAX_AI_FLEET_CARS];
    double AiFleetRecvSec = -10.0;
    TArray<FAiGateMarker> AiGateMarkers;
    double AiGateMarkersRecvSec = -10.0;
    TArray<FVector> AdsRefWorldPtsCm;
    double AdsRefRecvSec = -10.0;

    double TrafficSnapshotReceivedSec = -1.0;

    // 只读最佳圈幽灵车渲染槽（无碰撞、零物理参与）
    bool bGhostVisible = false;
    bool bGhostPoseValid = false;
    FVector GhostTargetWorldPosCm = FVector::ZeroVector;
    FQuat GhostTargetQuat = FQuat::Identity;
    FVector GhostSmoothedWorldPosCm = FVector::ZeroVector;
    FQuat GhostSmoothedQuat = FQuat::Identity;
    double GhostSteerDeg = 0.0;
    double GhostSpeedMps = 0.0;
    double GhostWheelSpinDeg = 0.0;
    double GhostWheelRadiusM = 0.315;
    FString GhostDesignId;
    FString LoadedGhostDesignId;

    UPROPERTY()
    TObjectPtr<AStaticMeshActor> GhostBodyActor;

    UPROPERTY()
    TObjectPtr<UStaticMeshComponent> GhostWheelComps[4];

    UPROPERTY()
    TObjectPtr<UMaterialInstanceDynamic> GhostTranslucentMid;

    // 智驾 3D 规划轨迹带、静态障碍物与感知框可视化池（仅在收到 ADTRAJ/ADOBS 时激活）
    struct FAdsObstacleVisual
    {
        FVector WorldPosCm = FVector::ZeroVector;
        double YawDeg = 0.0;
        FVector SizeCm = FVector(100.0, 100.0, 100.0);
        int32 Kind = 0; // 0=cone, 1=barrier, 2=parked_car, 3=perception_box
    };
    TArray<FVector> AdsTrajWorldPtsCm;
    int32 AdsTrajMode = 0; // 0=emerald, 1=amber, 2=coral
    double AdsTrajRecvSec = -10.0;
    TArray<FAdsObstacleVisual> AdsObstacles;
    double AdsObsRecvSec = -10.0;
    TArray<FAdsObstacleVisual> AdsPercBoxes;
    double AdsPercRecvSec = -10.0;
    struct FAdsPredLine
    {
        bool bThreat = false;
        TArray<FVector> WorldPtsCm;
    };
    TArray<FAdsPredLine> AdsPredLines;
    double AdsPredRecvSec = -10.0;

    UPROPERTY(Transient)
    TObjectPtr<AActor> AdsDebugRoot;

    UPROPERTY(Transient)
    TArray<TObjectPtr<UStaticMeshComponent>> AdsDebugComps;

    UPROPERTY(Transient)
    TArray<TObjectPtr<UMaterialInstanceDynamic>> AdsDebugMIDs;

    // 可选离线前视相机采集钩子（-CaptureCameraDir=<dir> -CaptureFps=10，默认关闭零开销）
    FString CaptureCameraDir;
    double CaptureFps = 10.0;
    double CaptureNextSec = 0.0;
    int32 CaptureFrameIdx = 0;

    UPROPERTY(Transient)
    TObjectPtr<USceneCaptureComponent2D> FrontCaptureComp;

    UPROPERTY(Transient)
    TObjectPtr<UTextureRenderTarget2D> FrontCaptureRT;

    void ParseAdTrajPacket(const FString& Payload);
    void ParseAdObsPacket(const FString& Payload, bool bPerception);
    void ParseAdPredPacket(const FString& Payload);
    void UpdateAdsDebugVisuals();
    void TickOfflineCameraCapture(float DeltaSeconds);

    void UpdateHudHints(float DeltaSeconds);

    void InitializeDefaultMapCatalog();
    void ApplyActiveMapMetaFromCatalog();
    void ApplyDefaultEventSpec(const FString& EventId);
    void UpdateCareerMarkers();
    FCoastSplinePoint SampleRoadForMarker(double StationM, double LateralM, double& OutPitchDeg) const;
    double DefaultStartStationM() const;
    void InitEndlessTilePools();
    void SetTileInstanceHidden(FEndlessTileInstance& Tile, bool bHide, bool bForce);
    void UpdateEndlessTileWindow(int64 NewBaseCell, bool bForce = false);
    void ParseTrafficPacket(const TCHAR* Fields);
    void ParseGhostPacket(const TCHAR* Fields);
    void EnsureGhostVisual(const FString& DesignId);
    void UpdateGhostVisual(float DeltaSeconds);
    void PrewarmTrafficPool();
    void EnsureTrafficSlotModel(FTrafficCarActorSlot& Slot, int32 ModelIdx);
    void EnsureDynamicLightPools();
    void UpdateMetroStreetLights();
    void UpdateTrafficVisuals(float DeltaSeconds);
    void LoadSplineFallback();
    void InitUdpBridge();
    void ShutdownUdpBridge();
    void LaunchEmbeddedSimBackend();
    void ShutdownEmbeddedSimBackend();
    void SendControlPacket(int32 KeysMask, int32 ActionFlag);
    void SendAnalogControlPacket(double Throttle, double Brake, double Steer, int32 ActionFlag, int32 KeysMask);
    bool PollHostPackets();
    void ParseStateJson(const FString& JsonText);
    void ParseAiXrayPacket(const FString& Payload);
    void ParseAiGhostPacket(const FString& Payload);
    void ParseAiFleetPacket(const FString& Payload);
    void ParseAiMarkPacket(const FString& Payload);
    void ParseAiEvoPacket(const FString& Payload);
    void ParseAiRacePacket(const FString& Payload);
    void ParseAiCoachPacket(const FString& Payload);
    void ParseAdRefPacket(const FString& Payload);
    void UpdateAiFleetVisuals(float DeltaSeconds);
    void ParseWeatherPacket(const FString& Payload);
    void EnsureWeatherFxActors();
    void RebuildLightningBoltGeometry(float AzimuthDeg, int32 SeedSeq);
    void UpdateDynamicWeatherVisuals(float DeltaSeconds);
    int32 PendingAiAutoAction = 0; // 0=无, 2=试跑AI, 3=录制示范, 4=3D群车演化, 5=6车AI锦标赛, 6=1v1宿敌
    FString PendingAiScenarioId;
    FString PendingAiSurfaceId;
    FString PendingAiChallengeId;
    FString PendingAiStylePreset;
    FString PendingAiInitMode;
    int32 PendingAiTraffic = 6;
    void UpdateCamera(float DeltaSeconds);
    void ApplyPendingCameraCut();
    void UpdateInputMode();
    void HandleMenuKeyboard(APlayerController* PC);
    void HandleWindowCommand(const FString& Cmd);
    void LoadVehicleManifest();
    void LoadVehicleLampLayout();
    void PrepareLampMaterials();
    void FitVehicleLamps(UStaticMeshComponent* Body, FVehicleLampRig& Rig,
        const FVehicleVisualAsset& Spec, bool bPlayer);
    void ApplyLampState(UStaticMeshComponent* Body, FVehicleLampRig& Rig, uint8 State);
    void UpdatePlayerLamps(bool bBraking);
    void EnsureWheelComponents();
    void EnsureCockpitComponents();
    void ApplyActiveCockpitProfile();
    void SetCockpitVisibility(bool bShowCockpit);
    UStaticMesh* LoadCachedMesh(const FString& AssetPath);
    void ApplyActiveVehicleMesh(const FString& DesignId);
    void SetupCarPaintMaterial();
    void UpdateWheelVisuals(float DeltaSeconds);
    void UpdateCockpitVisuals(float DeltaSeconds);
    void OptimizeSceneActors();
    void ApplyMapAtmosphereProfile();
    void UpdateAtmosphereRuntimeFx(float DeltaSeconds, bool bBrakingNow);
    void UpdateSmoothedCarPose(float DeltaSeconds);
    void ApplyWindowTitle();
    void BeginShaderPrewarm();
    void BuildShaderPrewarmQueue();
    void TickShaderPrewarm();
    void FinishShaderPrewarm(bool bTimedOut, uint32 Remaining, uint32 Async);
    void RemoveShaderPrewarm();
    void CompleteStartup();
    void TickPsoTour(float DeltaSeconds);

    void MountAtelierHud();
    void UnmountAtelierHud();
    void SyncCurrentGraphicsFromEngine();
    void ApplyGraphicsSettings(bool bSyncFromEngine);
    void ApplyReflectionPostProcess();
    void ApplySunShadowPreset(ADirectionalLight* Sun);
    void UpdatePerfEndlessDriving();
    void ApplyLaunchDisplayMode();
    void TickPerfBench();
    void WritePerfBenchReport();
};
