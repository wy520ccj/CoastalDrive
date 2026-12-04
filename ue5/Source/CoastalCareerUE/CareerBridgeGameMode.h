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
class UHierarchicalInstancedStaticMeshComponent;
class UMaterialInstanceDynamic;
class UMaterialInterface;
class UMaterialParameterCollection;
class UMaterialParameterCollectionInstance;
class UPointLightComponent;
class USceneCaptureComponent2D;
class USceneComponent;
class USkyLightComponent;
class USpotLightComponent;
class UStaticMesh;
class UStaticMeshComponent;
class UTextureRenderTarget2D;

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
    int32 Generation = 1;
    FString Algo = TEXT("ppo");
    int32 HiddenDim = 64;
    FString ScenarioId = TEXT("expressway-amber");
    FString SurfaceId = TEXT("dry");
    int32 TotalSteps = 0;
    double BestDistanceM = 0.0;
    double BestSpeedKmh = 0.0;
    int32 BestCollisions = 0;
    FString LicenseTier = TEXT("未考");
    double LicenseScore = 0.0;
};

struct FAiLicenseItem
{
    FString Label;
    double Score = 0.0;
    double DistanceM = 0.0;
    double SpeedKmh = 0.0;
    int32 Collisions = 0;
    bool bPassed = false;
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
    FString AiTrainingStatus;
    FString AiTrainingResult;
    FString AiTrainingScenarioId = TEXT("expressway-amber");
    FString AiTrainingScenarioName = TEXT("暮金红岩弯坡高速");
    FString AiTrainingSurfaceId = TEXT("dry");
    FString AiTrainingSurfaceName = TEXT("干爽沥青");
    FString AiTrainingAlgo = TEXT("ppo");
    int32 AiTrainingHiddenDim = 64;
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
    int32 AiTrainingUpdates = 0;
    int32 AiTrainingTotalSteps = 0;
    int32 AiTrainingStepsPerSec = 0;
    int32 AiTrainingCollisions = 0;
    int32 AiTrainingOvertakes = 0;
    int32 AiTrainingTrafficCount = 0;
    int32 AiTrainingDemoCount = 0;
    int32 AiTrainingDaggerCount = 0;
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
    int32 AiFailCollision = 0;
    int32 AiFailOffroad = 0;
    int32 AiFailStalled = 0;
    int32 AiFailFinished = 0;
    int32 AiFailTimeLimit = 0;
    int32 AiRadar[5] = { 0, 0, 0, 0, 0 };
    TArray<FAiDriverItem> AiRoster;
    TArray<FAiLicenseItem> AiLicenseItems;
    FAiXrayState AiXray;
    bool IsAiTrainingBusy() const { return AiTrainingStatus == TEXT("running") || AiTrainingStatus == TEXT("stopping"); }
    void OpenAiTraining();
    void LaunchAiTrialOnScenario(const FString& ScenarioId, const FString& SurfaceId);
    void LaunchAiDemoRecord(const FString& ScenarioId, const FString& SurfaceId, int32 TrafficCount);
    FString MapIdForAiScenario(const FString& ScenarioId) const;
    bool bHudHintsManualOverride = false;
    bool bHudHintsVisible = true;
    float HudHintsOpacity = 1.0f;
    bool bShowHudInShot = false;
    double ShotStation = -1.0;

    // 视图模型
    FString RunMode = TEXT("career");
    FString ActiveEventId = TEXT("coast-sprint");
    FString EventKind = TEXT("sprint");
    FString EventName = TEXT("沿海冲刺");
    FString EventGoal = TEXT("完成900米沿海组合弯");
    FString EventTip = TEXT("长右弯后接紧凑左右弯，入弯前刹车，出弯再加速。");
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
    FString RecommendedEventId = TEXT("coast-sprint");
    FString RecommendedEventName = TEXT("沿海冲刺");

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
    bool bAudioMuted = false;

    // 本机实时画面设置
    int32 WindowModeIdx = 0; // 0=窗口, 1=无边框全屏, 2=独占全屏
    int32 ResolutionIdx = 1;
    FIntPoint GetDisplayResolution() const;
    int32 QualityPresetIdx = 1; // 0=流畅, 1=均衡, 2=高画质
    int32 ScreenPctIdx = 2;  // 0=75%, 1=85%, 2=100%
    int32 FpsLimitIdx = 2;   // 0=60, 1=90, 2=120, 3=不限

    FString StatusNotice;
    FString ActiveMapId = TEXT("coast-club");
    FString ActiveUeLevel = TEXT("/Game/CoastSprint/CoastSprint");
    FString ActiveSplineName = TEXT("CoastSprint");
    FString ActiveMapName = TEXT("沿海冲刺");
    FString ActiveMapTheme = TEXT("午后晴海悬崖");
    FString SelectedMapId = TEXT("coast-club");
    FString SelectedEndlessMapId = TEXT("expressway-morning");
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
    FString SelectedEventId = TEXT("coast-sprint");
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

    TArray<FCareerWorldCallout> CareerWorldCallouts;

    UPROPERTY()
    TArray<TObjectPtr<UMaterialInstanceDynamic>> LampMaterials;

    UPROPERTY()
    TObjectPtr<UPointLightComponent> BrakeRoadLight;

    UPROPERTY()
    TObjectPtr<USpotLightComponent> HeadRoadLight;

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
    TObjectPtr<ADirectionalLight> ActiveSunLight;

    TArray<TPair<TWeakObjectPtr<USkyLightComponent>, float>> CalibratedSkyLights;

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
    int32 PendingAiAutoAction = 0; // 0=无, 2=自动试跑AI, 3=自动录制示范
    FString PendingAiScenarioId;
    FString PendingAiSurfaceId;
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
