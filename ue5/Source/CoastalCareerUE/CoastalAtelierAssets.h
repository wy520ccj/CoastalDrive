#pragma once

#include "CoreMinimal.h"
#include "Fonts/SlateFontInfo.h"
#include "Brushes/SlateRoundedBoxBrush.h"

class UTexture2D;

/** 落日黑曜石与琥珀金（Sunset Obsidian & Amber Gold）共享视觉令牌与 Slate 资源。 */
namespace AtelierTheme
{
    // 核心色彩令牌（与 src/ui/theme.py 对齐并适配 UE5 实时 3D 背景通透层次）
    inline const FLinearColor White = FLinearColor::FromSRGBColor(FColor(255, 255, 255, 255));
    inline const FLinearColor Soft = FLinearColor::FromSRGBColor(FColor(236, 241, 248, 255));
    inline const FLinearColor DarkSub = FLinearColor::FromSRGBColor(FColor(198, 208, 224, 255));
    inline const FLinearColor DarkLocked = FLinearColor::FromSRGBColor(FColor(142, 152, 170, 255));
    inline const FLinearColor Ink = FLinearColor::FromSRGBColor(FColor(16, 20, 28, 255));

    inline const FLinearColor Amber = FLinearColor::FromSRGBColor(FColor(255, 192, 54, 255));
    inline const FLinearColor AmberBright = FLinearColor::FromSRGBColor(FColor(255, 216, 96, 255));
    inline const FLinearColor AmberWash = FLinearColor::FromSRGBColor(FColor(49, 40, 27, 245));

    inline const FLinearColor SteelBg = FLinearColor::FromSRGBColor(FColor(35, 51, 72, 242));
    inline const FLinearColor SteelText = FLinearColor::FromSRGBColor(FColor(174, 209, 248, 255));
    inline const FLinearColor Pine = FLinearColor::FromSRGBColor(FColor(96, 229, 166, 255));
    inline const FLinearColor Bronze = FLinearColor::FromSRGBColor(FColor(230, 166, 118, 255));
    inline const FLinearColor Silver = FLinearColor::FromSRGBColor(FColor(207, 221, 241, 255));
    inline const FLinearColor Red = FLinearColor::FromSRGBColor(FColor(255, 104, 88, 255));

    inline const FLinearColor Obsidian = FLinearColor::FromSRGBColor(FColor(14, 18, 27, 230));
    inline const FLinearColor ObsidianDeep = FLinearColor::FromSRGBColor(FColor(10, 14, 22, 238));
    inline const FLinearColor CarbonCard = FLinearColor::FromSRGBColor(FColor(20, 26, 38, 218));
    inline const FLinearColor CarbonEdge = FLinearColor::FromSRGBColor(FColor(148, 168, 198, 68));
    inline const FLinearColor CarbonEdgeStrong = FLinearColor::FromSRGBColor(FColor(156, 176, 206, 118));
    inline const FLinearColor Divider = FLinearColor::FromSRGBColor(FColor(160, 180, 210, 46));
    inline const FLinearColor Scrim = FLinearColor::FromSRGBColor(FColor(10, 14, 22, 196));
    inline const FLinearColor Backdrop = FLinearColor::FromSRGBColor(FColor(9, 13, 21, 182));
    inline const FLinearColor PauseBackdrop = FLinearColor::FromSRGBColor(FColor(7, 10, 18, 136));
    inline const FLinearColor Pill = FLinearColor::FromSRGBColor(FColor(15, 20, 30, 214));
    inline const FLinearColor KeyBorder = FLinearColor::FromSRGBColor(FColor(168, 184, 206, 140));
    inline const FLinearColor TrackBg = FLinearColor::FromSRGBColor(FColor(200, 212, 226, 92));
    inline const FLinearColor SegOff = FLinearColor::FromSRGBColor(FColor(47, 60, 79, 168));
    inline const FLinearColor AssistOff = FLinearColor::FromSRGBColor(FColor(157, 171, 191, 210));
    inline const FLinearColor Shadow = FLinearColor::FromSRGBColor(FColor(0, 0, 0, 204));

    FSlateFontInfo FontBold(float SizePt);
    FSlateFontInfo FontRegular(float SizePt);
    FSlateFontInfo FontDisplay(float SizePt);
    FSlateFontInfo FontHudBold(float SizePt);
    FSlateFontInfo FontHudRegular(float SizePt);
    FSlateFontInfo FontHudDisplay(float SizePt);

    struct FSurfaces
    {
        FSlateRoundedBoxBrush Primary{Amber, 8.0f, AmberBright, 1.0f};
        FSlateRoundedBoxBrush PrimaryHover{AmberBright, 8.0f, Amber, 1.0f};
        FSlateRoundedBoxBrush Ghost{Pill, 8.0f, CarbonEdgeStrong, 1.0f};
        FSlateRoundedBoxBrush GhostHover{AmberWash, 8.0f, Amber, 1.25f};
        FSlateRoundedBoxBrush Disabled{Obsidian, 8.0f, CarbonEdge, 1.0f};
        FSlateRoundedBoxBrush CardIdle{CarbonCard, 8.0f, CarbonEdge, 1.0f};
        FSlateRoundedBoxBrush CardActive{AmberWash, 8.0f, Amber, 1.5f};
        FSlateRoundedBoxBrush RadioIdle{Pill, 10.0f, CarbonEdgeStrong, 1.0f, FVector2f(20.0f, 20.0f)};
        FSlateRoundedBoxBrush RadioActive{Amber, 10.0f, AmberBright, 1.0f, FVector2f(20.0f, 20.0f)};
        FSlateRoundedBoxBrush Dock{ObsidianDeep, 12.0f, CarbonEdge, 1.0f};
        FSlateRoundedBoxBrush Bar{ObsidianDeep, 0.0f, CarbonEdge, 0.0f};
        FSlateRoundedBoxBrush VehicleStrip{Obsidian, 10.0f, CarbonEdge, 1.0f};
        FSlateRoundedBoxBrush LeftTab{Obsidian, 8.0f, CarbonEdge, 1.0f};
        FSlateRoundedBoxBrush LeftTabHover{AmberWash, 8.0f, Amber, 1.0f};
        FSlateRoundedBoxBrush HudPanel{Scrim, 10.0f, CarbonEdge, 1.0f};
        FSlateRoundedBoxBrush HudPill{Pill, 8.0f, CarbonEdge, 1.0f};
        FSlateRoundedBoxBrush Keycap{Pill, 5.0f, KeyBorder, 1.0f};
        FSlateRoundedBoxBrush KeycapOnPrimary{FLinearColor::FromSRGBColor(FColor(16, 20, 28, 36)), 5.0f, FLinearColor::FromSRGBColor(FColor(16, 20, 28, 84)), 1.0f};
        FSlateRoundedBoxBrush TintedPill{FLinearColor::White, 5.0f, FLinearColor::Transparent, 0.0f};
        FSlateRoundedBoxBrush SubCard{CarbonCard, 8.0f, CarbonEdge, 1.0f};
        // 顶部灵动岛浮窗与全圆胶囊画刷（外层季节微光环 + 内层黑曜石玻璃胶囊，半高大圆角）
        FSlateRoundedBoxBrush DynamicIslandRim{
            FLinearColor::White,
            22.0f,
            FLinearColor::Transparent,
            0.0f};
        FSlateRoundedBoxBrush DynamicIslandShell{
            FLinearColor::FromSRGBColor(FColor(9, 13, 21, 238)),
            20.75f,
            FLinearColor::Transparent,
            0.0f};
        FSlateRoundedBoxBrush DynamicIslandOrb{
            FLinearColor::White,
            7.0f,
            FLinearColor::Transparent,
            0.0f};
        FSlateRoundedBoxBrush DynamicIslandDot{
            FLinearColor::White,
            2.5f,
            FLinearColor::Transparent,
            0.0f};
        FSlateRoundedBoxBrush DynamicIslandKey{
            FLinearColor::FromSRGBColor(FColor(255, 255, 255, 24)),
            9.0f,
            FLinearColor::FromSRGBColor(FColor(255, 255, 255, 58)),
            1.0f};
    };

    const FSurfaces& Surfaces();
    FString FormatStars(int32 Stars);
    FString FormatTimeCs(double Seconds);
    FString CarThumbPath(const FString& DesignId);
}

/** 从打包后的 Content/UI 目录按需加载并缓存落日工坊高清 PNG 贴图为 Slate 画刷。 */
class FCoastalAtelierAssets
{
public:
    static FCoastalAtelierAssets& Get();

    /** 加载相对路径如 TEXT("atelier/wordmark-brush.png")；缺失时返回 nullptr。 */
    const FSlateBrush* GetBrush(const FString& RelativePngPath);

    /** 在 GameMode EndPlay 时释放 Root 引用，避免内存泄漏。 */
    void Shutdown();

private:
    TMap<FString, TSharedPtr<FSlateBrush>> Brushes;
    TArray<UTexture2D*> PinnedTextures;
};
