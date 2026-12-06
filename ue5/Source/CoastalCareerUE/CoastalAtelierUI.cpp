#include "CoastalAtelierUI.h"

#include "CareerBridgeGameMode.h"
#include "CoastalAtelierAssets.h"
#include "Brushes/SlateColorBrush.h"
#include "Fonts/FontMeasure.h"
#include "Framework/Application/SlateApplication.h"
#include "Layout/Clipping.h"
#include "Rendering/DrawElements.h"
#include "Rendering/SlateResourceHandle.h"
#include "Styling/CoreStyle.h"
#include "Widgets/Images/SImage.h"
#include "Widgets/Input/SButton.h"
#include "Widgets/Input/SEditableTextBox.h"
#include "Widgets/Layout/SBorder.h"
#include "Widgets/Layout/SBox.h"
#include "Widgets/Layout/SScrollBox.h"
#include "Widgets/Layout/SScaleBox.h"
#include "Widgets/Layout/SWidgetSwitcher.h"
#include "Widgets/Notifications/SProgressBar.h"
#include "Widgets/Layout/SSpacer.h"
#include "Widgets/SBoxPanel.h"
#include "Widgets/SCompoundWidget.h"
#include "Widgets/SLeafWidget.h"
#include "Widgets/SOverlay.h"
#include "Widgets/SToolTip.h"
#include "Widgets/Text/STextBlock.h"

namespace
{
    using namespace AtelierTheme;

    const FSlateBrush* WhiteBox()
    {
        return FCoreStyle::Get().GetBrush("GenericWhiteBox");
    }

    const FSlateBrush* BrushOrWhite(const FString& RelPath)
    {
        if (const FSlateBrush* B = FCoastalAtelierAssets::Get().GetBrush(RelPath))
        {
            return B;
        }
        return WhiteBox();
    }

    const FSlateBrush* ResolveMapBrush(const FSimMapItem* Map)
    {
        auto TryRel = [](const FString& Rel) -> const FSlateBrush*
        {
            return Rel.IsEmpty() ? nullptr : FCoastalAtelierAssets::Get().GetBrush(Rel);
        };
        if (Map)
        {
            if (const FSlateBrush* B = TryRel(Map->Thumb)) return B;
            if (const FSlateBrush* B = TryRel(FString::Printf(TEXT("maps/%s.png"), *Map->Id))) return B;
            if (!Map->DefaultEventId.IsEmpty())
            {
                if (const FSlateBrush* B = TryRel(FString::Printf(TEXT("career/%s.png"), *Map->DefaultEventId))) return B;
            }
            if (Map->Id == TEXT("coast-club")) { if (const FSlateBrush* B = TryRel(TEXT("career/coast-sprint.png"))) return B; }
            else if (Map->Id == TEXT("ridge-club")) { if (const FSlateBrush* B = TryRel(TEXT("career/ridge-run.png"))) return B; }
            else if (Map->Id == TEXT("coast-final")) { if (const FSlateBrush* B = TryRel(TEXT("career/coastal-cup.png"))) return B; }
            else if (Map->Id == TEXT("budget-valley")) { if (const FSlateBrush* B = TryRel(TEXT("career/chase-valley.png"))) return B; }
            else if (Map->Id == TEXT("budget-bend") || Map->Id == TEXT("coastal-loop")) { if (const FSlateBrush* B = TryRel(TEXT("career/chase-coastal.png"))) return B; }
            else if (Map->Id == TEXT("expressway-morning")) { if (const FSlateBrush* B = TryRel(TEXT("career/first-drive.png"))) return B; }
            else if (Map->Id == TEXT("expressway-amber")) { if (const FSlateBrush* B = TryRel(TEXT("career/hill-traffic.png"))) return B; }
            else if (Map->Id == TEXT("four-seasons")) { if (const FSlateBrush* B = TryRel(TEXT("maps/expressway-amber.png"))) return B; }
        }
        return BrushOrWhite(TEXT("atelier/thumb-free.png"));
    }

    const FSlateBrush* ResolveEventBrush(const FSimEventItem* Ev)
    {
        auto TryRel = [](const FString& Rel) -> const FSlateBrush*
        {
            return Rel.IsEmpty() ? nullptr : FCoastalAtelierAssets::Get().GetBrush(Rel);
        };
        if (Ev)
        {
            if (const FSlateBrush* B = TryRel(Ev->Thumb)) return B;
            if (!Ev->MapId.IsEmpty())
            {
                if (const FSlateBrush* B = TryRel(FString::Printf(TEXT("maps/%s.png"), *Ev->MapId))) return B;
            }
            if (const FSlateBrush* B = TryRel(FString::Printf(TEXT("career/%s.png"), *Ev->Id))) return B;
        }
        return BrushOrWhite(TEXT("atelier/thumb-career.png"));
    }

    FString FormatMapLength(const FSimMapItem* Map)
    {
        if (Map && Map->bIsEndless)
        {
            return TEXT("无限里程");
        }
        const double DistanceM = Map ? Map->Distance : 900.0;
        if (DistanceM >= 1000.0)
        {
            return FString::Printf(TEXT("%.2f km"), DistanceM / 1000.0);
        }
        return FString::Printf(TEXT("%.0f m"), DistanceM);
    }

    FString FormatTrafficDensityLabel(const FString& Density)
    {
        if (Density == TEXT("light")) return TEXT("稀疏 (6 车)");
        if (Density == TEXT("busy")) return TEXT("繁忙 (18 车)");
        return TEXT("常规 (12 车)");
    }

    FString FormatMapRouteKind(const FSimMapItem* Map)
    {
        if (!Map) return TEXT("海岸赛段");
        if (Map->Track == TEXT("coastal")) return TEXT("闭合环线");
        if (Map->RoadShape == TEXT("straight")) return TEXT("三车道直道高速");
        if (Map->RoadShape == TEXT("hills")) return TEXT("起伏山海高速");
        return TEXT("主题山海赛段");
    }

    TSharedRef<SWidget> MakeIcon(const FString& RelPath, float W, float H, FLinearColor Tint = White)
    {
        if (const FSlateBrush* B = FCoastalAtelierAssets::Get().GetBrush(RelPath))
        {
            return SNew(SBox).WidthOverride(W).HeightOverride(H)
            [
                SNew(SImage).Image(B).ColorAndOpacity(Tint)
            ];
        }
        return SNew(SBox).WidthOverride(W).HeightOverride(H);
    }

    TSharedRef<SWidget> MakeWordmark(float W = 216.0f, float H = 40.0f)
    {
        if (const FSlateBrush* B = FCoastalAtelierAssets::Get().GetBrush(TEXT("atelier/wordmark-brush.png")))
        {
            return SNew(SBox).WidthOverride(W).HeightOverride(H)
            [
                SNew(SImage).Image(B).ColorAndOpacity(White)
            ];
        }
        return SNew(STextBlock)
            .Text(FText::FromString(TEXT("COASTAL DRIVE")))
            .Font(FontDisplay(24.0f))
            .ColorAndOpacity(White);
    }

    TSharedRef<SWidget> MakeShowroomTopBar(const TAttribute<FText>& Caption, TSharedRef<SWidget> Tabs)
    {
        return SNew(SBorder)
            .BorderImage(&Surfaces().Bar)
            .Padding(FMargin(32.0f, 9.0f, 26.0f, 10.0f))
            [
                SNew(SHorizontalBox)
                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                [
                    SNew(SVerticalBox)
                    + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Left)
                    [ MakeWordmark(196.0f, 36.0f) ]
                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 3.0f, 0.0f, 0.0f))
                    [ SNew(STextBlock).Text(Caption).Font(FontRegular(13.5f)).ColorAndOpacity(Soft) ]
                ]
                + SHorizontalBox::Slot().FillWidth(1.0f).HAlign(HAlign_Center).VAlign(VAlign_Center)
                [ Tabs ]
            ];
    }

    TSharedRef<SWidget> MakePillBadge(const TAttribute<FText>& TextAttr, FLinearColor Bg, FLinearColor Fg, float FontPt = 11.5f, bool bDisplay = false)
    {
        return SNew(SBorder)
            .BorderImage(&Surfaces().TintedPill)
            .BorderBackgroundColor(Bg)
            .Padding(FMargin(8.0f, 3.0f))
            [
                SNew(STextBlock)
                .Text(TextAttr)
                .Font(bDisplay ? FontDisplay(FontPt) : FontBold(FontPt))
                .ColorAndOpacity(Fg)
            ];
    }

    TSharedRef<SWidget> MakeAtelierButton(
        const TAttribute<FText>& LabelAttr,
        bool bPrimary,
        TFunction<FReply()> OnClick,
        const FString& IconRelPath = TEXT(""),
        float Height = 52.0f,
        TAttribute<bool> EnabledAttr = true)
    {
        TSharedRef<SHorizontalBox> Inner = SNew(SHorizontalBox);
        if (!IconRelPath.IsEmpty())
        {
            Inner->AddSlot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 10.0f, 0.0f))
            [
                MakeIcon(IconRelPath, 22.0f, 22.0f, bPrimary ? Ink : White)
            ];
        }
        Inner->AddSlot().AutoWidth().VAlign(VAlign_Center)
        [
            SNew(STextBlock)
            .Text(LabelAttr)
            .Font(bPrimary ? FontBold(17.0f) : FontRegular(15.5f))
            .ColorAndOpacity_Lambda([bPrimary, EnabledAttr]() -> FSlateColor
            {
                const bool bEn = EnabledAttr.Get(true);
                if (!bEn) return DarkLocked;
                return bPrimary ? Ink : White;
            })
        ];

        TSharedPtr<SButton> Btn;
        SAssignNew(Btn, SButton)
            .ButtonStyle(FCoreStyle::Get(), "NoBorder")
            .IsFocusable(false)
            .ContentPadding(FMargin(0.0f))
            .IsEnabled(EnabledAttr)
            .OnClicked_Lambda([OnClick]() { return OnClick(); });

        TWeakPtr<SButton> WeakBtn = Btn;
        Btn->SetContent(
            SNew(SBox).HeightOverride(Height)
            [
                SNew(SBorder)
                .BorderImage_Lambda([WeakBtn, bPrimary, EnabledAttr]() -> const FSlateBrush*
                {
                    const FSurfaces& Style = Surfaces();
                    if (!EnabledAttr.Get(true)) return &Style.Disabled;
                    const bool bHovered = WeakBtn.IsValid() && WeakBtn.Pin()->IsHovered();
                    if (bPrimary) return bHovered ? &Style.PrimaryHover : &Style.Primary;
                    return bHovered ? &Style.GhostHover : &Style.Ghost;
                })
                .HAlign(HAlign_Center)
                .VAlign(VAlign_Center)
                .Padding(FMargin(16.0f, 0.0f))
                [
                    Inner
                ]
            ]
        );
        return Btn.ToSharedRef();
    }

    TSharedRef<SWidget> MakeAtelierButtonText(
        const FString& Label,
        bool bPrimary,
        TFunction<FReply()> OnClick,
        const FString& IconRelPath = TEXT(""),
        float Height = 52.0f,
        bool bEnabled = true)
    {
        return MakeAtelierButton(FText::FromString(Label), bPrimary, MoveTemp(OnClick), IconRelPath, Height, bEnabled);
    }

    const FProgressBarStyle& AtelierBarStyle()
    {
        static const FProgressBarStyle Style = FProgressBarStyle()
            .SetBackgroundImage(FSlateColorBrush(TrackBg))
            .SetFillImage(FSlateColorBrush(FLinearColor::White));
        return Style;
    }

    TSharedRef<SWidget> MakeStepArrow(const TCHAR* Glyph, TFunction<void()> OnClick, TAttribute<bool> EnabledAttr = true)
    {
        TSharedPtr<SButton> Btn;
        SAssignNew(Btn, SButton)
            .ButtonStyle(FCoreStyle::Get(), "NoBorder")
            .IsFocusable(false)
            .ContentPadding(FMargin(0.0f))
            .IsEnabled(EnabledAttr)
            .OnClicked_Lambda([OnClick, EnabledAttr]()
            {
                if (EnabledAttr.Get(true))
                {
                    OnClick();
                }
                return FReply::Handled();
            });

        TWeakPtr<SButton> WeakBtn = Btn;
        Btn->SetContent(
            SNew(SBox).WidthOverride(30.0f).HeightOverride(28.0f)
            [
                SNew(SBorder)
                .BorderImage(WhiteBox())
                .BorderBackgroundColor_Lambda([WeakBtn, EnabledAttr]() -> FSlateColor
                {
                    if (!EnabledAttr.Get(true)) return Obsidian;
                    const bool bHov = WeakBtn.IsValid() && WeakBtn.Pin()->IsHovered();
                    return bHov ? Amber : CarbonCard;
                })
                .HAlign(HAlign_Center)
                .VAlign(VAlign_Center)
                [
                    SNew(STextBlock)
                    .Text(FText::FromString(Glyph))
                    .Font(FontBold(15.0f))
                    .ColorAndOpacity_Lambda([WeakBtn, EnabledAttr]() -> FSlateColor
                    {
                        if (!EnabledAttr.Get(true)) return DarkLocked;
                        const bool bHov = WeakBtn.IsValid() && WeakBtn.Pin()->IsHovered();
                        return bHov ? Ink : White;
                    })
                ]
            ]
        );
        return Btn.ToSharedRef();
    }

    TSharedRef<SWidget> MakeStatBar(const TCHAR* Name, TFunction<float()> FracFn, TFunction<FString()> ValueFn)
    {
        return SNew(SHorizontalBox)
            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
            [
                SNew(SBox).WidthOverride(36.0f)
                [
                    SNew(STextBlock)
                    .Text(FText::FromString(Name))
                    .Font(FontRegular(13.0f))
                    .ColorAndOpacity(DarkSub)
                ]
            ]
            + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center).Padding(FMargin(6.0f, 0.0f, 8.0f, 0.0f))
            [
                SNew(SBox).HeightOverride(4.0f)
                [
                    SNew(SProgressBar)
                    .Style(&AtelierBarStyle())
                    .BorderPadding(FVector2D::ZeroVector)
                    .FillColorAndOpacity(Amber)
                    .Percent_Lambda([FracFn]() -> TOptional<float> { return FMath::Clamp(FracFn(), 0.05f, 1.0f); })
                ]
            ]
            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
            [
                SNew(SBox).MinDesiredWidth(84.0f).HAlign(HAlign_Right)
                [
                    SNew(STextBlock)
                    .Text_Lambda([ValueFn]() { return FText::FromString(ValueFn()); })
                    .Font(FontDisplay(13.0f))
                    .ColorAndOpacity(Soft)
                ]
            ];
    }

    const TArray<float>& TrainingChartSeries(const ACareerBridgeGameMode* Game, int32 MetricIdx)
    {
        static const TArray<float> Empty;
        if (!Game) return Empty;
        if (MetricIdx == 1) return Game->AiTrainingSpeedPoints;
        if (MetricIdx == 2) return Game->AiTrainingSafetyPoints;
        if (MetricIdx == 3) return Game->AiTrainingRewardPoints;
        return Game->AiTrainingPoints;
    }

    FVector2f TrainingChartRange(const ACareerBridgeGameMode* Game, int32 MetricIdx = 0)
    {
        if (MetricIdx == 2) return FVector2f(0.0f, 100.0f);
        const TArray<float>& Series = TrainingChartSeries(Game, MetricIdx);
        if (!Game || Series.IsEmpty())
        {
            if (MetricIdx == 1) return FVector2f(0.0f, 140.0f);
            if (MetricIdx == 3) return FVector2f(-20.0f, 120.0f);
            return FVector2f(0.0f, 1000.0f);
        }
        float Low = Series[0];
        float High = Series[0];
        if (MetricIdx == 0 && Game->AiTrainingBaselineM >= 0.0)
        {
            Low = FMath::Min(Low, static_cast<float>(Game->AiTrainingBaselineM));
            High = FMath::Max(High, static_cast<float>(Game->AiTrainingBaselineM));
        }
        else if (MetricIdx == 1 && Game->AiTrainingBaselineSpeedKmh >= 0.0)
        {
            Low = FMath::Min(Low, static_cast<float>(Game->AiTrainingBaselineSpeedKmh));
            High = FMath::Max(High, static_cast<float>(Game->AiTrainingBaselineSpeedKmh));
        }
        for (const float Val : Series)
        {
            Low = FMath::Min(Low, Val);
            High = FMath::Max(High, Val);
        }
        const float Step = (MetricIdx == 0) ? 50.0f : 10.0f;
        const float Pad = (MetricIdx == 0) ? 20.0f : 5.0f;
        const float MinBound = (MetricIdx == 3) ? FMath::FloorToFloat((Low - Pad) / Step) * Step
            : FMath::Max(0.0f, FMath::FloorToFloat((Low - Pad) / Step) * Step);
        float MaxBound = FMath::CeilToFloat((High + Pad) / Step) * Step;
        if (MaxBound <= MinBound + 1.0f) MaxBound = MinBound + Step;
        return FVector2f(MinBound, MaxBound);
    }

    class SAiTrainingChart : public SLeafWidget
    {
    public:
        SLATE_BEGIN_ARGS(SAiTrainingChart) : _MetricIndex(0) {}
            SLATE_ARGUMENT(TWeakObjectPtr<ACareerBridgeGameMode>, GameMode)
            SLATE_ATTRIBUTE(int32, MetricIndex)
        SLATE_END_ARGS()

        void Construct(const FArguments& InArgs)
        {
            GM = InArgs._GameMode;
            MetricIndex = InArgs._MetricIndex;
            ForceVolatile(true);
        }

        FVector2D ComputeDesiredSize(float) const override { return FVector2D(560.0, 178.0); }

        int32 OnPaint(const FPaintArgs&, const FGeometry& Geometry, const FSlateRect&,
            FSlateWindowElementList& Elements, int32 Layer, const FWidgetStyle&, bool) const override
        {
            const ACareerBridgeGameMode* Game = GM.Get();
            if (!Game) return Layer;

            const int32 Metric = MetricIndex.Get(0);
            const TArray<float>& Series = TrainingChartSeries(Game, Metric);
            const float Width = Geometry.GetLocalSize().X - 10.0f;
            const float Height = Geometry.GetLocalSize().Y - 12.0f;
            const auto Paint = Geometry.ToPaintGeometry();
            const FVector2f Range = TrainingChartRange(Game, Metric);
            const auto Y = [Height, Range](float V)
            { return 6.0f + Height * (1.0f - FMath::Clamp((V - Range.X) / FMath::Max(1e-3f, Range.Y - Range.X), 0.0f, 1.0f)); };
            const auto Line = [&](int32 At, TArray<FVector2f> Points, FLinearColor Color, float Thickness)
            {
                FSlateDrawElement::MakeLines(Elements, At, Paint, MoveTemp(Points),
                    ESlateDrawEffect::None, Color, true, Thickness);
            };
            for (const float V : { Range.X, (Range.X + Range.Y) * 0.5f, Range.Y })
            {
                Line(Layer, { FVector2f(6.0f, Y(V)), FVector2f(Width, Y(V)) }, CarbonEdge, 1.0f);
            }
            const double BaseVal = (Metric == 0) ? Game->AiTrainingBaselineM
                : (Metric == 1 ? Game->AiTrainingBaselineSpeedKmh : -1.0);
            if (BaseVal >= 0.0)
            {
                const float BaseY = Y(static_cast<float>(BaseVal));
                for (float X = 6.0f; X < Width; X += 14.0f)
                {
                    Line(Layer + 1, { FVector2f(X, BaseY), FVector2f(FMath::Min(Width, X + 7.0f), BaseY) }, DarkLocked, 1.0f);
                }
            }
            const FLinearColor Curve = (Metric == 2)
                ? FLinearColor::FromSRGBColor(FColor(92, 224, 146))
                : (Metric == 3 ? FLinearColor::FromSRGBColor(FColor(248, 184, 78))
                    : FLinearColor::FromSRGBColor(FColor(88, 222, 209)));
            TArray<FVector2f> Points;
            const int32 Count = Series.Num();
            float MaxVal = -1e9f;
            for (int32 I = 0; I < Count; ++I)
            {
                const float X = 10.0f + FMath::Max(1.0f, Width - 14.0f) * I / FMath::Max(8, Count - 1);
                Points.Add(FVector2f(X, Y(Series[I])));
                MaxVal = FMath::Max(MaxVal, Series[I]);
            }
            if (Points.Num() >= 2)
            {
                Line(Layer + 2, Points, Curve, 2.2f);
            }
            for (int32 I = 0; I < Points.Num(); ++I)
            {
                const FVector2f Point = Points[I];
                const bool bBest = (Metric == 0 && Game->AiTrainingBestM >= 0.0)
                    ? (FMath::Abs(Game->AiTrainingBestM - Series[I]) < 0.05)
                    : (FMath::Abs(MaxVal - Series[I]) < 0.05f);
                const bool bAccepted = !Game->AiTrainingPointAccepted.IsValidIndex(I) || Game->AiTrainingPointAccepted[I];
                const FLinearColor DotCol = bBest ? Amber : (bAccepted ? Curve : DarkLocked);
                const float DotThick = bBest ? 4.8f : (bAccepted ? 3.2f : 2.0f);
                Line(Layer + 3, { Point - FVector2f(2.5f, 0.0f), Point + FVector2f(2.5f, 0.0f) }, DotCol, DotThick);
            }
            return Layer + 3;
        }
    private:
        TWeakObjectPtr<ACareerBridgeGameMode> GM;
        TAttribute<int32> MetricIndex;
    };

    class SCoastalMinimap : public SLeafWidget
    {
    public:
        SLATE_BEGIN_ARGS(SCoastalMinimap) {}
            SLATE_ARGUMENT(TWeakObjectPtr<ACareerBridgeGameMode>, GameMode)
        SLATE_END_ARGS()

        void Construct(const FArguments& InArgs)
        {
            GM = InArgs._GameMode;
            TitleFont = FontHudBold(13.5f);
            ForceVolatile(true);
        }

        virtual FVector2D ComputeDesiredSize(float) const override
        {
            return FVector2D(SizePx, SizePx);
        }

        virtual int32 OnPaint(const FPaintArgs&, const FGeometry& Allotted, const FSlateRect&,
            FSlateWindowElementList& Elements, int32 Layer, const FWidgetStyle&, bool) const override
        {
            const ACareerBridgeGameMode* Game = GM.Get();
            if (!Game)
            {
                return Layer;
            }
            const FVector2f MapSize(SizePx, SizePx);
            const FGeometry Map = Allotted.MakeChild(MapSize, FSlateLayoutTransform(float(Allotted.GetLocalSize().X / SizePx)));
            FSlateDrawElement::MakeBox(Elements, Layer, Map.ToPaintGeometry(),
                &Surfaces().HudPanel, ESlateDrawEffect::None, Scrim);

            const bool bHighway = Game->IsHighwayHud();
            const bool bCareerStraightCue = (Game->RunMode == TEXT("career"))
                && (Game->EventKind == TEXT("parking") || Game->EventKind == TEXT("slalom"));
            static const FString RadarTitle(TEXT("车流雷达"));
            static const FString RouteTitle(TEXT("路网导航"));
            static const FString SlalomTitle(TEXT("绕桩门位"));
            static const FString ParkingTitle(TEXT("停车区导引"));
            const FString& MapTitle = bHighway ? RadarTitle
                : (Game->RunMode == TEXT("career") && Game->EventKind == TEXT("slalom") ? SlalomTitle
                : (Game->RunMode == TEXT("career") && Game->EventKind == TEXT("parking") ? ParkingTitle : RouteTitle));
            FSlateDrawElement::MakeText(Elements, Layer + 2,
                Map.ToPaintGeometry(FVector2f(150.0f, 18.0f), FSlateLayoutTransform(FVector2f(11.0f, 8.0f))),
                MapTitle, TitleFont, ESlateDrawEffect::None, Soft);

            const FVector2f Anchor(SizePx * 0.5f, SizePx * 0.72f);
            const FVector Car = Game->GetHudCarWorldPosition();
            const FVector Forward = FRotator(0.0, Game->GetHudCarYaw(), 0.0).Vector();
            const FVector Right(-Forward.Y, Forward.X, 0.0);
            const double Station = Game->GetHudRoadStation();
            const double LatScale = bHighway ? 2.05 : (bCareerStraightCue ? 1.85 : 0.46);
            const double FwdScale = bHighway ? 0.48 : (bCareerStraightCue ? 0.50 : 0.44);
            auto Project = [&](const FVector& World)
            {
                const FVector DeltaM = (World - Car) * 0.01;
                // 高速与绕桩/停车横向适度放大，使三条车道与宽门左右偏置清晰可辨。
                return Anchor + FVector2f(
                    float(FVector::DotProduct(DeltaM, Right) * LatScale),
                    float(-FVector::DotProduct(DeltaM, Forward) * FwdScale));
            };
            auto Line = [&](int32 At, TArray<FVector2f> Points, FLinearColor Color, float Width)
            {
                FSlateDrawElement::MakeLines(Elements, At, Map.ToPaintGeometry(), MoveTemp(Points),
                    ESlateDrawEffect::None, Color, true, Width);
            };
            const FSlateRenderTransform Transform = Map.GetAccumulatedRenderTransform();
            TArray<FSlateVertex> Vertices;
            TArray<SlateIndex> Indices;
            Vertices.Reserve(152);
            Indices.Reserve(228);
            auto Quad = [&](FVector2f A, FVector2f B, FVector2f C, FVector2f D, const FLinearColor& Color)
            {
                const SlateIndex Base = SlateIndex(Vertices.Num());
                for (const FVector2f Point : { A, B, C, D })
                {
                    Vertices.Add(FSlateVertex::Make<ESlateVertexRounding::Disabled>(
                        Transform, Point, FVector2f::ZeroVector, Color.ToFColorSRGB()));
                }
                for (int32 Index : { 0, 1, 2, 2, 3, 0 })
                {
                    Indices.Add(SlateIndex(Base + Index));
                }
            };
            auto Fill = [&](int32 At)
            {
                if (Vertices.Num() > 0)
                {
                    FSlateDrawElement::MakeCustomVerts(Elements, At, FSlateResourceHandle(),
                        Vertices, Indices, nullptr, 0, 0);
                    Vertices.Reset();
                    Indices.Reset();
                }
            };

            const FGeometry Plot = Map.MakeChild(FVector2f(SizePx - 16.0f, SizePx - 34.0f),
                FSlateLayoutTransform(FVector2f(8.0f, 26.0f)));
            Elements.PushClip(FSlateClippingZone(Plot));
            if (bHighway || bCareerStraightCue)
            {
                constexpr int32 Segments = 28;
                constexpr double Laterals[] = { -6.75, -2.25, 2.25, 6.75 };
                TArray<FVector2f> Lines[4];
                for (TArray<FVector2f>& Points : Lines)
                {
                    Points.Reserve(Segments + 1);
                }
                for (int32 Index = 0; Index <= Segments; ++Index)
                {
                    const double SampleStation = Station - 55.0 + Index * (245.0 / Segments);
                    const FCoastSplinePoint Center = Game->SampleEndlessAnalytical(SampleStation, 0.0);
                    const FVector RoadRight = FRotator(0.0, Center.YawDeg + 90.0, 0.0).Vector();
                    for (int32 Lane = 0; Lane < 4; ++Lane)
                    {
                        Lines[Lane].Add(Project(Center.PosCm + RoadRight * (Laterals[Lane] * 100.0)));
                    }
                    if (Index > 0)
                    {
                        Quad(Lines[0][Index - 1], Lines[3][Index - 1], Lines[3][Index], Lines[0][Index],
                            FLinearColor(0.11f, 0.14f, 0.17f, 0.69f));
                    }
                }
                Fill(Layer + 2);
                const FLinearColor RoadEdge(0.57f, 0.64f, 0.70f, 0.67f);
                Line(Layer + 3, MoveTemp(Lines[0]), RoadEdge, 1.0f);
                Line(Layer + 3, MoveTemp(Lines[3]), RoadEdge, 1.0f);
                for (int32 Lane : { 1, 2 })
                {
                    FSlateDrawElement::MakeDashedLines(Elements, Layer + 3, Map.ToPaintGeometry(),
                        MoveTemp(Lines[Lane]), ESlateDrawEffect::None, RoadEdge.CopyWithNewOpacity(0.46f), 0.8f, 4.0f);
                }

                if (bCareerStraightCue)
                {
                    const double StartS = Game->CareerStartProgressM;
                    if (Game->EventKind == TEXT("parking"))
                    {
                        const double CenterS = StartS + Game->GoalDistanceM;
                        auto DrawZone = [&](double HalfLenM, const FLinearColor& FillCol)
                        {
                            const FCoastSplinePoint P0 = Game->SampleEndlessAnalytical(CenterS - HalfLenM, 0.0);
                            const FCoastSplinePoint P1 = Game->SampleEndlessAnalytical(CenterS + HalfLenM, 0.0);
                            const FVector R0 = FRotator(0.0, P0.YawDeg + 90.0, 0.0).Vector();
                            const FVector R1 = FRotator(0.0, P1.YawDeg + 90.0, 0.0).Vector();
                            Quad(Project(P0.PosCm - R0 * 660.0), Project(P0.PosCm + R0 * 660.0),
                                 Project(P1.PosCm + R1 * 660.0), Project(P1.PosCm - R1 * 660.0), FillCol);
                        };
                        DrawZone(20.0, FLinearColor(0.10f, 0.76f, 0.94f, 0.28f));
                        DrawZone(10.0, FLinearColor(0.84f, 0.90f, 0.96f, 0.34f));
                        DrawZone(3.0, FLinearColor(1.00f, 0.74f, 0.14f, 0.62f));
                        DrawZone(0.65, FLinearColor(1.0f, 0.98f, 0.92f, 0.95f));
                        Fill(Layer + 4);
                    }
                    else if (Game->EventKind == TEXT("slalom"))
                    {
                        int32 NextIdx = INDEX_NONE;
                        for (int32 i = 0; i < Game->ActiveEventGates.Num(); ++i)
                        {
                            if (Game->GetCareerGateState(i) == 0) { NextIdx = i; break; }
                        }
                        const double HwCm = Game->ActiveGateHalfWidthM * 100.0;
                        for (int32 i = 0; i < Game->ActiveEventGates.Num(); ++i)
                        {
                            const double Gs = StartS + Game->ActiveEventGates[i].X;
                            const double Gl = Game->ActiveEventGates[i].Y;
                            const int32 St = Game->GetCareerGateState(i);
                            const FLinearColor GCol = (St == 1) ? FLinearColor(0.16f, 0.88f, 0.42f, 0.95f)
                                : (St == 2 ? FLinearColor(0.98f, 0.24f, 0.16f, 0.95f)
                                : (i == NextIdx ? AmberBright : FLinearColor(0.16f, 0.78f, 0.96f, 0.92f)));
                            const FCoastSplinePoint GPt = Game->SampleEndlessAnalytical(Gs, Gl);
                            const FVector GR = FRotator(0.0, GPt.YawDeg + 90.0, 0.0).Vector();
                            const FVector GF = FRotator(0.0, GPt.YawDeg, 0.0).Vector();
                            const FVector2f L0 = Project(GPt.PosCm - GR * HwCm - GF * 140.0);
                            const FVector2f R0 = Project(GPt.PosCm + GR * HwCm - GF * 140.0);
                            const FVector2f R1 = Project(GPt.PosCm + GR * HwCm + GF * 140.0);
                            const FVector2f L1 = Project(GPt.PosCm - GR * HwCm + GF * 140.0);
                            Quad(L0, R0, R1, L1, GCol);
                        }
                        Fill(Layer + 4);
                    }
                }
                else
                {
                    const bool bFlash = FMath::Fmod(Game->GetHudTime() * 1.65, 1.0) < 0.5;
                    for (const FTrafficCarState& Npc : Game->GetHudTrafficStates())
                    {
                        const double AheadM = FVector::DotProduct(Npc.WorldPosCm - Car, Forward) * 0.01;
                        if (AheadM < -55.0 || AheadM > 190.0)
                        {
                            continue;
                        }
                        const FVector2f Pos = Project(Npc.WorldPosCm);
                        if (Pos.X < 8.0f || Pos.X > SizePx - 8.0f || Pos.Y < 26.0f || Pos.Y > SizePx - 8.0f)
                        {
                            continue;
                        }
                        const FVector NpcForward = FRotator(0.0, Npc.Rot.Yaw, 0.0).Vector();
                        const FVector2f Along = (Project(Npc.WorldPosCm + NpcForward * 100.0) - Pos).GetSafeNormal();
                        const FVector2f Across(-Along.Y, Along.X);
                        const FLinearColor Color = bFlash && (Npc.bSigL || Npc.bSigR)
                            ? AmberBright : (Npc.bBraking ? Red : FLinearColor(0.82f, 0.90f, 1.0f));
                        const FVector2f A = Along * 3.0f;
                        const FVector2f W = Across * 2.0f;
                        Quad(Pos - A - W, Pos + A - W, Pos + A + W, Pos - A + W, Color);
                    }
                    Fill(Layer + 4);
                }
            }
            else if (const TArray<FCoastSplinePoint>& Points = Game->GetHudSplinePoints(); Points.Num() >= 2)
            {
                const bool bLoop = Game->ActiveMapId == TEXT("coastal-loop");
                const double First = bLoop ? Station - 35.0 : FMath::Max(Station - 35.0, Points[0].StationM);
                const double Last = bLoop ? Station + 220.0 : FMath::Min(Station + 220.0, Points.Last().StationM);
                if (Last > First)
                {
                    TArray<FVector2f> Centerline;
                    constexpr int32 Segments = 42;
                    Centerline.Reserve(Segments + 1);
                    for (int32 Index = 0; Index <= Segments; ++Index)
                    {
                        const double S = FMath::Lerp(First, Last, double(Index) / Segments);
                        Centerline.Add(Project(Game->SampleSpline(S, 0.0).PosCm));
                    }
                    Line(Layer + 2, Centerline, FLinearColor(0.02f, 0.025f, 0.031f, 0.90f), 7.0f);
                    Line(Layer + 3, MoveTemp(Centerline), Soft, 2.5f);

                    const double Finish = Game->GetHudFinishStation();
                    const bool bAtLoopSeam = bLoop && Points[0].StationM >= First && Points[0].StationM <= Last;
                    if (Game->GoalDistanceM > 0.0 && ((Finish >= First && Finish <= Last) || bAtLoopSeam))
                    {
                        const FCoastSplinePoint Goal = Game->SampleSpline(Finish, 0.0);
                        const FVector2f Pos = Project(Goal.PosCm);
                        const FVector2f Ahead = (Project(Goal.PosCm + FRotator(0.0, Goal.YawDeg, 0.0).Vector() * 100.0) - Pos).GetSafeNormal();
                        const FVector2f Across(-Ahead.Y, Ahead.X);
                        for (int32 Col = 0; Col < 6; ++Col)
                        {
                            const FVector2f A = Pos + Across * (float(Col) * 3.0f - 9.0f) - Ahead * 3.0f;
                            const FVector2f B = A + Across * 3.0f;
                            const FVector2f C = B + Ahead * 3.0f;
                            const FVector2f D = A + Ahead * 3.0f;
                            Quad(A, B, C, D, Col % 2 == 0 ? AmberBright : Ink);
                            Quad(D, C, C + Ahead * 3.0f, D + Ahead * 3.0f, Col % 2 == 0 ? Ink : AmberBright);
                        }
                        Fill(Layer + 4);
                    }
                }
            }
            const FVector2f Tip = Anchor + FVector2f(0.0f, -8.0f);
            const FVector2f Left = Anchor + FVector2f(-7.0f, 6.0f);
            const FVector2f Notch = Anchor + FVector2f(0.0f, 2.5f);
            const FVector2f RightWing = Anchor + FVector2f(7.0f, 6.0f);
            Quad(Tip, Left, Notch, RightWing, AmberBright);
            Fill(Layer + 5);
            Line(Layer + 6, { Tip, Left, Notch, RightWing, Tip }, Ink.CopyWithNewOpacity(0.90f), 1.0f);
            Elements.PopClip();
            return Layer + 6;
        }

    private:
        static constexpr float SizePx = 176.0f;
        TWeakObjectPtr<ACareerBridgeGameMode> GM;
        FSlateFontInfo TitleFont;
    };

    /** 3D 锚定生涯路标浮牌（停车区中心 / 绕桩宽门编号与方向 / 终点线距离）。 */
    class SCareerWorldCallouts : public SLeafWidget
    {
    public:
        SLATE_BEGIN_ARGS(SCareerWorldCallouts) {}
            SLATE_ARGUMENT(TWeakObjectPtr<ACareerBridgeGameMode>, GameMode)
        SLATE_END_ARGS()

        void Construct(const FArguments& InArgs)
        {
            GM = InArgs._GameMode;
            PrimaryTitleFont = FontHudBold(15.5f);
            SecondaryTitleFont = FontHudBold(13.0f);
            SubFont = FontHudRegular(12.0f);
            ForceVolatile(true);
        }

        virtual FVector2D ComputeDesiredSize(float) const override
        {
            return FVector2D::ZeroVector;
        }

        virtual int32 OnPaint(const FPaintArgs&, const FGeometry& Allotted, const FSlateRect&,
            FSlateWindowElementList& Elements, int32 Layer, const FWidgetStyle&, bool) const override
        {
            const ACareerBridgeGameMode* Game = GM.Get();
            if (!Game || Game->RunMode != TEXT("career"))
            {
                return Layer;
            }
            const TArray<FCareerWorldCallout>& Callouts = Game->GetCareerWorldCallouts();
            if (Callouts.IsEmpty())
            {
                return Layer;
            }
            const FVector2f LocalSize = Allotted.GetLocalSize();
            if (LocalSize.X < 64.0f || LocalSize.Y < 64.0f)
            {
                return Layer;
            }
            const float Aspect = LocalSize.X / LocalSize.Y;
            TSharedRef<FSlateFontMeasure> Measure = FSlateApplication::Get().GetRenderer()->GetFontMeasureService();
            const FSlateBrush* PillBrush = &Surfaces().HudPill;
            const FSlateBrush* WB = WhiteBox();

            for (const FCareerWorldCallout& Cue : Callouts)
            {
                FVector2f NormXY;
                if (!Game->ProjectWorldToViewportNorm(Cue.WorldPosCm, Aspect, NormXY))
                {
                    continue;
                }
                const float Cx = FMath::Clamp(NormXY.X * LocalSize.X, 150.0f, LocalSize.X - 150.0f);
                const float Cy = FMath::Clamp(NormXY.Y * LocalSize.Y, 92.0f, LocalSize.Y - 120.0f);

                const FSlateFontInfo& TitleFont = Cue.bPrimary ? PrimaryTitleFont : SecondaryTitleFont;
                const FVector2D TitleSz = Measure->Measure(Cue.Title, TitleFont);
                const FVector2D SubSz = Cue.Subtitle.IsEmpty() ? FVector2D::ZeroVector : Measure->Measure(Cue.Subtitle, SubFont);
                const float PadX = Cue.bPrimary ? 15.0f : 11.0f;
                const float PadY = Cue.bPrimary ? 7.0f : 5.0f;
                const float GapX = Cue.Subtitle.IsEmpty() ? 0.0f : 10.0f;
                const float BoxW = float(TitleSz.X + SubSz.X) + PadX * 2.0f + GapX + 6.0f;
                const float BoxH = FMath::Max(float(TitleSz.Y), float(SubSz.Y)) + PadY * 2.0f;
                const float LeftX = Cx - BoxW * 0.5f;
                const float TopY = Cy - BoxH;

                const float Alpha = Cue.bPrimary ? 0.94f : 0.80f;
                FSlateDrawElement::MakeBox(Elements, Layer,
                    Allotted.ToPaintGeometry(FVector2f(BoxW, BoxH), FSlateLayoutTransform(FVector2f(LeftX, TopY))),
                    PillBrush, ESlateDrawEffect::None, FLinearColor(0.05f, 0.06f, 0.08f, Alpha));
                // 左侧色条强调
                FSlateDrawElement::MakeBox(Elements, Layer + 1,
                    Allotted.ToPaintGeometry(FVector2f(4.0f, BoxH - 8.0f), FSlateLayoutTransform(FVector2f(LeftX + 5.0f, TopY + 4.0f))),
                    WB, ESlateDrawEffect::None, Cue.AccentColor.CopyWithNewOpacity(Alpha));
                // 下方指向锚杆细线
                FSlateDrawElement::MakeBox(Elements, Layer + 1,
                    Allotted.ToPaintGeometry(FVector2f(2.0f, 12.0f), FSlateLayoutTransform(FVector2f(Cx - 1.0f, TopY + BoxH))),
                    WB, ESlateDrawEffect::None, Cue.AccentColor.CopyWithNewOpacity(Alpha * 0.85f));
                // 主标题
                FSlateDrawElement::MakeText(Elements, Layer + 2,
                    Allotted.ToPaintGeometry(FVector2f(float(TitleSz.X) + 8.0f, float(TitleSz.Y) + 4.0f),
                        FSlateLayoutTransform(FVector2f(LeftX + PadX + 4.0f, TopY + (BoxH - float(TitleSz.Y)) * 0.5f))),
                    Cue.Title, TitleFont, ESlateDrawEffect::None, White.CopyWithNewOpacity(Alpha));
                // 距离副标题
                if (!Cue.Subtitle.IsEmpty())
                {
                    FSlateDrawElement::MakeText(Elements, Layer + 2,
                        Allotted.ToPaintGeometry(FVector2f(float(SubSz.X) + 8.0f, float(SubSz.Y) + 4.0f),
                            FSlateLayoutTransform(FVector2f(LeftX + PadX + 4.0f + float(TitleSz.X) + GapX,
                                TopY + (BoxH - float(SubSz.Y)) * 0.5f))),
                        Cue.Subtitle, SubFont, ESlateDrawEffect::None, Cue.AccentColor.CopyWithNewOpacity(Alpha));
                }
            }
            return Layer + 3;
        }

    private:
        TWeakObjectPtr<ACareerBridgeGameMode> GM;
        FSlateFontInfo PrimaryTitleFont;
        FSlateFontInfo SecondaryTitleFont;
        FSlateFontInfo SubFont;
    };

    /** 落日工坊中文驾驶 HUD。 */
    class SCoastalAtelierHud : public SCompoundWidget
    {
    public:
        SLATE_BEGIN_ARGS(SCoastalAtelierHud) {}
            SLATE_ARGUMENT(TWeakObjectPtr<ACareerBridgeGameMode>, GameMode)
        SLATE_END_ARGS()

        void Construct(const FArguments& InArgs)
        {
            GM = InArgs._GameMode;
            const FSlateBrush* WB = WhiteBox();
            const FSlateFontInfo FBold24 = FontHudBold(22.0f);
            const FSlateFontInfo FBold16 = FontHudBold(15.5f);
            const FSlateFontInfo FBold14 = FontHudBold(13.0f);
            const FSlateFontInfo FReg16 = FontHudRegular(15.0f);
            const FSlateFontInfo FReg14 = FontHudRegular(13.5f);
            const FSlateFontInfo FReg12 = FontHudRegular(13.0f);
            const FSlateFontInfo FNum58 = FontHudDisplay(52.0f);
            const FSlateFontInfo FNum44 = FontHudDisplay(40.0f);
            const FSlateFontInfo FNum24 = FontHudDisplay(22.0f);
            const FSlateFontInfo FGear = FontDisplay(18.0f);
            const FSlateFontInfo FNum13 = FontHudDisplay(13.5f);
            const FSlateFontInfo FCount = FontHudDisplay(112.0f);

            auto MakeKeycap = [&](const TCHAR* KeyText) -> TSharedRef<SWidget>
            {
                return SNew(SBorder)
                    .BorderImage(&Surfaces().Keycap)
                    .Padding(FMargin(8.0f, 3.0f))
                    [
                        SNew(STextBlock)
                        .Text(FText::FromString(KeyText))
                        .Font(FBold14)
                        .ColorAndOpacity(White)
                    ];
            };

            TSharedRef<SHorizontalBox> RpmBar = SNew(SHorizontalBox);
            for (int32 i = 0; i < 22; ++i)
            {
                RpmBar->AddSlot().AutoWidth().Padding(FMargin(0.0f, 0.0f, 2.5f, 0.0f))
                [
                    SNew(SBox).WidthOverride(10.0f).HeightOverride(8.0f)
                    [
                        SNew(SBorder)
                        .BorderImage(WB)
                        .BorderBackgroundColor_Lambda([this, i]() -> FSlateColor
                        {
                            if (!GM.IsValid()) return SegOff;
                            const int32 Active = FMath::RoundToInt(FMath::Clamp(GM->CarRpm / 7000.0, 0.0, 1.0) * 22.0);
                            if (i < Active) return i >= 19 ? Red : (i >= 12 ? Amber : White);
                            return SegOff;
                        })
                    ]
                ];
            }

            auto MakePedal = [&](const FLinearColor& Color, bool bBrake) -> TSharedRef<SWidget>
            {
                return SNew(SBox).WidthOverride(272.5f).HeightOverride(3.6f)
                [
                    SNew(SOverlay)
                    + SOverlay::Slot()[ SNew(SBorder).BorderImage(WB).BorderBackgroundColor(TrackBg) ]
                    + SOverlay::Slot().HAlign(HAlign_Left)
                    [
                        SNew(SBox).WidthOverride_Lambda([this, bBrake]() -> FOptionalSize
                        {
                            if (!GM.IsValid()) return 0.0f;
                            return 272.5f * (bBrake ? GM->GetHudBrake() : GM->GetHudThrottle());
                        })
                        [ SNew(SBorder).BorderImage(WB).BorderBackgroundColor(Color) ]
                    ]
                ];
            };

            auto MakeAssist = [&](const TCHAR* Label, int32 EnBit, int32 ActBit) -> TSharedRef<SWidget>
            {
                auto GetColor = [this, EnBit, ActBit]() -> FSlateColor
                {
                    if (!GM.IsValid()) return Soft;
                    const bool bEn = (GM->AssistsMask & (1 << EnBit)) != 0;
                    const bool bAct = (GM->AssistsMask & (1 << ActBit)) != 0;
                    return bAct ? Pine : (bEn ? Soft : AssistOff);
                };
                return SNew(SVerticalBox)
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        SNew(STextBlock)
                        .Text(FText::FromString(Label))
                        .Font(FBold14)
                        .ColorAndOpacity_Lambda(GetColor)

                    ]
                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 3.0f, 0.0f, 0.0f))
                    [
                        SNew(SBox).WidthOverride(28.0f).HeightOverride(2.5f)
                        [
                            SNew(SBorder).BorderImage(WB).BorderBackgroundColor_Lambda(GetColor)
                        ]
                    ];
            };

            static const FLinearColor GpLiveryPalette[6] = {
                FLinearColor(0.92f, 0.16f, 0.16f, 1.0f),
                FLinearColor(0.10f, 0.48f, 0.96f, 1.0f),
                FLinearColor(0.12f, 0.82f, 0.48f, 1.0f),
                FLinearColor(0.98f, 0.72f, 0.14f, 1.0f),
                FLinearColor(0.72f, 0.28f, 0.96f, 1.0f),
                FLinearColor(0.90f, 0.93f, 0.98f, 1.0f),
            };
            TSharedRef<SVerticalBox> GpStandingsRows = SNew(SVerticalBox);
            for (int32 RowIdx = 0; RowIdx < 6; ++RowIdx)
            {
                GpStandingsRows->AddSlot().AutoHeight().Padding(0.0f, 2.5f)
                [
                    SNew(SBorder).BorderImage(WB).Padding(FMargin(0.0f, 0.0f, 10.0f, 0.0f))
                    .Visibility_Lambda([this, RowIdx]()
                    {
                        return (GM.IsValid() && RowIdx < GM->AiRaceHud.Standings.Num())
                            ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    .BorderBackgroundColor_Lambda([this, RowIdx]() -> FSlateColor
                    {
                        if (GM.IsValid() && RowIdx < GM->AiRaceHud.Standings.Num() && GM->AiRaceHud.Standings[RowIdx].bFocused)
                        {
                            return FLinearColor(0.28f, 0.21f, 0.05f, 0.92f);
                        }
                        return FLinearColor(0.05f, 0.07f, 0.11f, 0.82f);
                    })
                    [
                        SNew(SHorizontalBox)
                        // 车队涂装色条（与 3D 实车漆面一一对应）
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Fill).Padding(0.0f, 0.0f, 8.0f, 0.0f)
                        [
                            SNew(SBox).WidthOverride(4.0f).HeightOverride(28.0f)
                            [
                                SNew(SBorder).BorderImage(WB)
                                .BorderBackgroundColor_Lambda([this, RowIdx]() -> FSlateColor
                                {
                                    if (!GM.IsValid() || RowIdx >= GM->AiRaceHud.Standings.Num()) return White;
                                    const int32 Skin = FMath::Abs(GM->AiRaceHud.Standings[RowIdx].SkinIdx) % 6;
                                    return GpLiveryPalette[Skin];
                                })
                            ]
                        ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.0f, 0.0f, 8.0f, 0.0f)
                        [
                            SNew(SBox).WidthOverride(24.0f)
                            [
                                SNew(STextBlock).Font(FBold14)
                                .ColorAndOpacity_Lambda([RowIdx]() -> FSlateColor
                                {
                                    return RowIdx == 0 ? Amber : White;
                                })
                                .Text_Lambda([RowIdx]()
                                {
                                    return FText::FromString(FString::Printf(TEXT("P%d"), RowIdx + 1));
                                })
                            ]
                        ]
                        + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                        [
                            SNew(STextBlock).Font(FReg12).ColorAndOpacity(White)
                            .OverflowPolicy(ETextOverflowPolicy::Ellipsis)
                            .Text_Lambda([this, RowIdx]()
                            {
                                if (!GM.IsValid() || RowIdx >= GM->AiRaceHud.Standings.Num()) return FText::GetEmpty();
                                return FText::FromString(GM->AiRaceHud.Standings[RowIdx].Name);
                            })
                        ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(8.0f, 0.0f)
                        [
                            SNew(STextBlock).Font(FBold14)
                            .ColorAndOpacity_Lambda([RowIdx]() -> FSlateColor
                            {
                                return RowIdx == 0 ? Amber : FLinearColor(0.55f, 0.88f, 0.96f, 1.0f);
                            })
                            .Text_Lambda([this, RowIdx]()
                            {
                                if (!GM.IsValid() || RowIdx >= GM->AiRaceHud.Standings.Num()) return FText::GetEmpty();
                                const FAiGpStandingRow& R = GM->AiRaceHud.Standings[RowIdx];
                                if (R.bFinished) return FText::FromString(TEXT("完赛"));
                                if (RowIdx == 0) return FText::FromString(TEXT("领跑"));
                                return FText::FromString(FString::Printf(TEXT("-%.0fm"), R.GapM));
                            })
                        ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                        [
                            SNew(SBox).WidthOverride(34.0f).HAlign(HAlign_Right)
                            [
                                SNew(STextBlock).Font(FNum13).ColorAndOpacity(Soft)
                                .Text_Lambda([this, RowIdx]()
                                {
                                    if (!GM.IsValid() || RowIdx >= GM->AiRaceHud.Standings.Num()) return FText::GetEmpty();
                                    return FText::FromString(FString::Printf(TEXT("%.0f"), GM->AiRaceHud.Standings[RowIdx].SpeedKmh));
                                })
                            ]
                        ]
                    ]
                ];
            }

            ChildSlot
            [
                SNew(SOverlay)
                .Visibility_Lambda([this]()
                {
                    if (!GM.IsValid()) return EVisibility::Collapsed;
                    if (GM->ShotStation >= 0.0) return GM->bShowHudInShot ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    return (GM->RacePhaseCode == 1 || GM->RacePhaseCode == 2)
                        ? EVisibility::HitTestInvisible
                        : EVisibility::Collapsed;
                })

                // 0) 全屏 3D 锚定生涯赛段路标浮牌（置于最底层不遮挡四角 HUD）
                + SOverlay::Slot().HAlign(HAlign_Fill).VAlign(VAlign_Fill)
                [
                    SNew(SCareerWorldCallouts).GameMode(GM)
                ]

                // 1) 左上角：赛段标题 + 进度% + 计时 + 琥珀进度条 + 距终点 + 三星目标
                + SOverlay::Slot().HAlign(HAlign_Left).VAlign(VAlign_Top).Padding(FMargin(34.0f, 28.0f, 0.0f, 0.0f))
                [
                    SNew(SVerticalBox)
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        SNew(SBorder)
                        .BorderImage(&Surfaces().HudPanel)
                        .Padding(FMargin(0.0f, 10.0f, 22.0f, 12.0f))
                        [
                            SNew(SVerticalBox)
                            + SVerticalBox::Slot().AutoHeight()
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Fill)
                                [
                                    SNew(SBox).WidthOverride(4.0f).HeightOverride(30.0f)
                                    [ SNew(SBorder).BorderImage(WB).BorderBackgroundColor(Amber) ]
                                ]
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(12.0f, 0.0f, 0.0f, 0.0f))
                                [
                                    SNew(STextBlock)
                                    .Text_Lambda([this]()
                                    {
                                        if (!GM.IsValid()) return FText::FromString(TEXT("沿海冲刺"));
                                        if (GM->AiArenaMode == TEXT("live_evo"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("3D 群车演化 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->AiArenaMode == TEXT("grand_prix"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("6 车 AI 锦标赛 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->AiArenaMode == TEXT("rival_1v1"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("1v1 宿敌对决 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->RunMode == TEXT("endless"))
                                        {
                                            const TCHAR* Prefix = GM->bAiTrainingTrial ? TEXT("训练试跑")
                                                : (GM->bAiDemoRecording ? TEXT("示范录制") : TEXT("无限高速"));
                                            return FText::FromString(FString::Printf(TEXT("%s · %s"), Prefix, *GM->ActiveMapName));
                                        }
                                        if (GM->RunMode == TEXT("distance_challenge"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("5 公里挑战 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->RunMode == TEXT("free_drive"))
                                        {
                                            const TCHAR* Prefix = GM->bAiTrainingTrial ? TEXT("训练试跑")
                                                : (GM->bAiDemoRecording ? TEXT("示范录制") : TEXT("自由驾驶"));
                                            return FText::FromString(FString::Printf(TEXT("%s · %s"), Prefix, *GM->ActiveMapName));
                                        }
                                        return FText::FromString(GM->EventName);
                                    })
                                    .Font(FBold24)
                                    .ColorAndOpacity(White)

                                ]
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(16.0f, 4.0f, 0.0f, 4.0f))
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Bottom)
                                [
                                    SNew(SBox).MinDesiredWidth(118.0f)
                                    [
                                        SNew(STextBlock)
                                        .Text_Lambda([this]()
                                        {
                                            if (!GM.IsValid()) return FText::FromString(TEXT("0%"));
                                            if (GM->RunMode == TEXT("endless"))
                                            {
                                                return FText::FromString(FString::Printf(TEXT("%.2f km"), GM->CarProgressM / 1000.0));
                                            }
                                            const double Goal = (GM->RunMode == TEXT("distance_challenge"))
                                                ? FMath::Max(5000.0, GM->GoalDistanceM)
                                                : FMath::Max(1.0, GM->GoalDistanceM);
                                            const double Frac = FMath::Clamp(GM->CarProgressM / Goal, 0.0, 1.0);
                                            return FText::FromString(FString::Printf(TEXT("%.0f%%"), Frac * 100.0));
                                        })
                                        .Font(FNum44)
                                        .ColorAndOpacity(White)

                                    ]
                                ]
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Bottom).Padding(FMargin(14.0f, 0.0f, 0.0f, 6.0f))
                                [
                                    SNew(STextBlock)
                                    .Text_Lambda([this]()
                                    {
                                        return FText::FromString(GM.IsValid() ? FormatTimeCs(GM->RaceElapsedS) : TEXT("00:00.00"));
                                    })
                                    .Font(FNum24)
                                    .ColorAndOpacity(White)

                                ]
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(16.0f, 2.0f, 0.0f, 8.0f))
                            [
                                SNew(SBox).WidthOverride(280.0f).HeightOverride(3.0f)
                                [
                                    SNew(SOverlay)
                                    + SOverlay::Slot()[ SNew(SBorder).BorderImage(WB).BorderBackgroundColor(TrackBg) ]
                                    + SOverlay::Slot().HAlign(HAlign_Left)
                                    [
                                        SNew(SBox)
                                        .WidthOverride_Lambda([this]() -> FOptionalSize
                                        {
                                            if (!GM.IsValid()) return 0.0f;
                                            if (GM->RunMode == TEXT("endless"))
                                            {
                                                return 280.0f * float(FMath::Fmod(FMath::Max(0.0, GM->CarProgressM), 1000.0) / 1000.0);
                                            }
                                            const double Goal = (GM->RunMode == TEXT("distance_challenge"))
                                                ? FMath::Max(5000.0, GM->GoalDistanceM)
                                                : FMath::Max(1.0, GM->GoalDistanceM);
                                            return 280.0f * float(FMath::Clamp(GM->CarProgressM / Goal, 0.0, 1.0));
                                        })
                                        [ SNew(SBorder).BorderImage(WB).BorderBackgroundColor(Amber) ]
                                    ]
                                ]
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(16.0f, 0.0f, 0.0f, 0.0f))
                            [
                                SNew(STextBlock)
                                .Text_Lambda([this]()
                                {
                                    if (!GM.IsValid()) return FText::FromString(TEXT("距终点 900 米"));
                                    if (GM->RunMode == TEXT("endless"))
                                    {
                                        if (GM->bAiTrainingTrial)
                                        {
                                            return FText::FromString(FString::Printf(TEXT("%d 辆车 | 碰撞 %d 次 | A/D/S 救车纠偏 | T 交还 AI | Esc 暂停或返回"),
                                                GM->AiTrainingTrafficCount, GM->EndlessCollisions));
                                        }
                                        if (GM->bAiDemoRecording)
                                        {
                                            return FText::FromString(FString::Printf(TEXT("示范录制中  ·  碰撞 %d 次  |  Esc 暂停或返回"),
                                                GM->EndlessCollisions));
                                        }
                                        return FText::FromString(FString::Printf(TEXT("无限巡航  ·  %s  ·  碰撞 %d 次"),
                                            *FormatTrafficDensityLabel(GM->TrafficDensity), GM->EndlessCollisions));
                                    }
                                    if (GM->RunMode == TEXT("distance_challenge"))
                                    {
                                        return FText::FromString(FString::Printf(TEXT("已驶 %.2f / 5.00 km  ·  碰撞 %d 次"),
                                            GM->CarProgressM / 1000.0, GM->EndlessCollisions));
                                    }
                                    if (GM->RunMode == TEXT("free_drive"))
                                    {
                                        if (GM->bAiTrainingTrial)
                                        {
                                            return FText::FromString(FString::Printf(TEXT("已行驶 %.0f 米 | 碰撞 %d 次 | A/D/S 救车纠偏 | T 交还 AI | Esc 暂停或返回"),
                                                GM->CarProgressM, GM->EndlessCollisions));
                                        }
                                        if (GM->bAiDemoRecording)
                                        {
                                            return FText::FromString(FString::Printf(TEXT("已行驶 %.0f 米 | 示范录制中 | Esc 暂停或返回"),
                                                GM->CarProgressM));
                                        }
                                        return FText::FromString(FString::Printf(TEXT("已行驶 %.0f 米  ·  %s"), GM->CarProgressM, *GM->ActiveCarName));
                                    }
                                    if (GM->RunMode == TEXT("career") && GM->EventKind == TEXT("parking"))
                                    {
                                        const double SignedErr = (GM->CareerParkingSignedErrM > -9000.0)
                                            ? GM->CareerParkingSignedErrM : (GM->CarProgressM - GM->GoalDistanceM);
                                        const double AbsErr = FMath::Abs(SignedErr);
                                        if (AbsErr <= 20.0)
                                        {
                                            if (GM->CareerStoppingPct > 0.02f)
                                            {
                                                return FText::FromString(FString::Printf(TEXT("距停车中心 %.1f 米  ·  停稳 %.0f%%"),
                                                    AbsErr, GM->CareerStoppingPct * 100.0f));
                                            }
                                            return FText::FromString(FString::Printf(TEXT("已进停车区  ·  距中心 %.1f 米"), AbsErr));
                                        }
                                        if (SignedErr > 0.0)
                                        {
                                            return FText::FromString(FString::Printf(TEXT("已超出停车中心 +%.1f 米"), SignedErr));
                                        }
                                        return FText::FromString(FString::Printf(TEXT("距停车中心 %.0f 米"), FMath::Max(0.0, -SignedErr)));
                                    }
                                    if (GM->RunMode == TEXT("career") && GM->EventKind == TEXT("slalom"))
                                    {
                                        return FText::FromString(FString::Printf(TEXT("已过 %d / %d 门  ·  距终点 %.0f 米"),
                                            GM->GetCareerGatesPassedCount(), FMath::Max(5, GM->GetCareerGatesTotalCount()),
                                            FMath::Max(0.0, GM->GoalDistanceM - GM->CarProgressM)));
                                    }
                                    return FText::FromString(FString::Printf(TEXT("距终点 %.0f 米"), FMath::Max(0.0, GM->GoalDistanceM - GM->CarProgressM)));
                                })
                                .Font(FReg16)
                                .ColorAndOpacity(White)

                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(16.0f, 8.0f, 0.0f, 0.0f))
                            [
                                SNew(SHorizontalBox)
                                .Visibility_Lambda([this]()
                                {
                                    return (GM.IsValid() && GM->RunMode == TEXT("career") && GM->EventKind == TEXT("slalom"))
                                        ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                                })
                                + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(0.0f, 0.0f, 6.0f, 0.0f))
                                [
                                    SNew(SBorder).BorderImage(&Surfaces().TintedPill).Padding(FMargin(8.0f, 2.0f))
                                    .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                                    {
                                        const int32 S = GM.IsValid() ? GM->GetCareerGateState(0) : 0;
                                        return S == 1 ? FLinearColor(0.16f, 0.85f, 0.42f) : (S == 2 ? Red : AmberBright);
                                    })
                                    [ SNew(STextBlock).Text(FText::FromString(TEXT("1 左"))).Font(FBold14).ColorAndOpacity(Ink) ]
                                ]
                                + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(0.0f, 0.0f, 6.0f, 0.0f))
                                [
                                    SNew(SBorder).BorderImage(&Surfaces().TintedPill).Padding(FMargin(8.0f, 2.0f))
                                    .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                                    {
                                        const int32 S = GM.IsValid() ? GM->GetCareerGateState(1) : 0;
                                        const bool bNext = GM.IsValid() && S == 0 && GM->GetCareerGateState(0) != 0;
                                        return S == 1 ? FLinearColor(0.16f, 0.85f, 0.42f) : (S == 2 ? Red : (bNext ? AmberBright : FLinearColor(0.24f, 0.30f, 0.36f, 0.92f)));
                                    })
                                    [ SNew(STextBlock).Text(FText::FromString(TEXT("2 右"))).Font(FBold14)
                                      .ColorAndOpacity_Lambda([this]() -> FSlateColor
                                      {
                                          const int32 S = GM.IsValid() ? GM->GetCareerGateState(1) : 0;
                                          const bool bNext = GM.IsValid() && S == 0 && GM->GetCareerGateState(0) != 0;
                                          return (S != 0 || bNext) ? FSlateColor(Ink) : FSlateColor(White);
                                      }) ]
                                ]
                                + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(0.0f, 0.0f, 6.0f, 0.0f))
                                [
                                    SNew(SBorder).BorderImage(&Surfaces().TintedPill).Padding(FMargin(8.0f, 2.0f))
                                    .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                                    {
                                        const int32 S = GM.IsValid() ? GM->GetCareerGateState(2) : 0;
                                        const bool bNext = GM.IsValid() && S == 0 && GM->GetCareerGateState(1) != 0;
                                        return S == 1 ? FLinearColor(0.16f, 0.85f, 0.42f) : (S == 2 ? Red : (bNext ? AmberBright : FLinearColor(0.24f, 0.30f, 0.36f, 0.92f)));
                                    })
                                    [ SNew(STextBlock).Text(FText::FromString(TEXT("3 左"))).Font(FBold14)
                                      .ColorAndOpacity_Lambda([this]() -> FSlateColor
                                      {
                                          const int32 S = GM.IsValid() ? GM->GetCareerGateState(2) : 0;
                                          const bool bNext = GM.IsValid() && S == 0 && GM->GetCareerGateState(1) != 0;
                                          return (S != 0 || bNext) ? FSlateColor(Ink) : FSlateColor(White);
                                      }) ]
                                ]
                                + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(0.0f, 0.0f, 6.0f, 0.0f))
                                [
                                    SNew(SBorder).BorderImage(&Surfaces().TintedPill).Padding(FMargin(8.0f, 2.0f))
                                    .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                                    {
                                        const int32 S = GM.IsValid() ? GM->GetCareerGateState(3) : 0;
                                        const bool bNext = GM.IsValid() && S == 0 && GM->GetCareerGateState(2) != 0;
                                        return S == 1 ? FLinearColor(0.16f, 0.85f, 0.42f) : (S == 2 ? Red : (bNext ? AmberBright : FLinearColor(0.24f, 0.30f, 0.36f, 0.92f)));
                                    })
                                    [ SNew(STextBlock).Text(FText::FromString(TEXT("4 右"))).Font(FBold14)
                                      .ColorAndOpacity_Lambda([this]() -> FSlateColor
                                      {
                                          const int32 S = GM.IsValid() ? GM->GetCareerGateState(3) : 0;
                                          const bool bNext = GM.IsValid() && S == 0 && GM->GetCareerGateState(2) != 0;
                                          return (S != 0 || bNext) ? FSlateColor(Ink) : FSlateColor(White);
                                      }) ]
                                ]
                                + SHorizontalBox::Slot().AutoWidth()
                                [
                                    SNew(SBorder).BorderImage(&Surfaces().TintedPill).Padding(FMargin(8.0f, 2.0f))
                                    .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                                    {
                                        const int32 S = GM.IsValid() ? GM->GetCareerGateState(4) : 0;
                                        const bool bNext = GM.IsValid() && S == 0 && GM->GetCareerGateState(3) != 0;
                                        return S == 1 ? FLinearColor(0.16f, 0.85f, 0.42f) : (S == 2 ? Red : (bNext ? AmberBright : FLinearColor(0.24f, 0.30f, 0.36f, 0.92f)));
                                    })
                                    [ SNew(STextBlock).Text(FText::FromString(TEXT("5 终"))).Font(FBold14)
                                      .ColorAndOpacity_Lambda([this]() -> FSlateColor
                                      {
                                          const int32 S = GM.IsValid() ? GM->GetCareerGateState(4) : 0;
                                          const bool bNext = GM.IsValid() && S == 0 && GM->GetCareerGateState(3) != 0;
                                          return (S != 0 || bNext) ? FSlateColor(Ink) : FSlateColor(White);
                                      }) ]
                                ]
                            ]
                        ]
                    ]
                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(12.0f, 10.0f, 0.0f, 0.0f))
                    [
                        SNew(SHorizontalBox)
                        .Visibility_Lambda([this]()
                        {
                            const bool bIsCareer = GM.IsValid() && GM->RunMode == TEXT("career");
                            return bIsCareer ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                        })
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                        [
                            SNew(STextBlock).Text(FText::FromString(TEXT("★"))).Font(FBold24).ColorAndOpacity(Amber)

                        ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(8.0f, 0.0f, 0.0f, 0.0f))
                        [
                            SNew(STextBlock)
                            .Text_Lambda([this]()
                            {
                                if (!GM.IsValid()) return FText::FromString(TEXT("三星目标 55 秒"));
                                if (GM->EventKind == TEXT("parking"))
                                {
                                    return FText::FromString(FString::Printf(TEXT("三星目标 距中心 ≤ %.0f 米"), GM->GoldTargetS));
                                }
                                if (GM->EventKind == TEXT("slalom"))
                                {
                                    return FText::FromString(FString::Printf(TEXT("三星目标 全过 5 门且 ≤ %.0f 秒"), GM->GoldTargetS));
                                }
                                return FText::FromString(FString::Printf(TEXT("三星目标 %.0f 秒"), GM->GoldTargetS));
                            })
                            .Font(FReg16).ColorAndOpacity(White)
                        ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(10.0f, 0.0f, 0.0f, 0.0f))
                        [
                            SNew(SBorder).BorderImage(&Surfaces().TintedPill).Padding(FMargin(9.0f, 3.0f))
                            .Visibility_Lambda([this]()
                            {
                                return (GM.IsValid() && GM->EventKind != TEXT("parking"))
                                    ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                            })
                            .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                            {
                                const double Remaining = GM.IsValid() ? GM->GoldTargetS - GM->RaceElapsedS : 0.0;
                                if (Remaining <= 0.0) return FLinearColor(0.48f, 0.51f, 0.55f, 0.90f);
                                return Remaining < 8.0 ? FLinearColor(1.0f, 0.42f, 0.19f) : AmberBright;
                            })
                            [
                                SNew(STextBlock).Font(FBold14).ColorAndOpacity(Ink)
                                .Text_Lambda([this]()
                                {
                                    const double Remaining = GM.IsValid() ? GM->GoldTargetS - GM->RaceElapsedS : 0.0;
                                    return FText::FromString(Remaining <= 0.0 ? FString(TEXT("冲刺二星"))
                                        : FString::Printf(TEXT("余 %.1f 秒"), FMath::Max(0.1, Remaining)));
                                })
                            ]
                        ]
                    ]
                ]

                // 2) 右上角：暂停、电台与车头朝上的路网
                + SOverlay::Slot().HAlign(HAlign_Right).VAlign(VAlign_Top).Padding(FMargin(0.0f, 28.0f, 34.0f, 0.0f))
                [
                    SNew(SVerticalBox)
                    + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right)
                    [
                        SNew(SBorder).BorderImage(&Surfaces().HudPill).Padding(FMargin(9.0f, 8.0f, 16.0f, 8.0f))
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [ SNew(SBox).WidthOverride(3.0f).HeightOverride(18.0f)[ SNew(SBorder).BorderImage(WB).BorderBackgroundColor(Amber) ] ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(10.0f, 0.0f, 0.0f, 0.0f))
                            [ SNew(STextBlock).Text(FText::FromString(TEXT("Esc  暂停"))).Font(FReg16).ColorAndOpacity(White) ]
                        ]
                    ]
                    + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right).Padding(FMargin(0.0f, 8.0f, 2.0f, 0.0f))
                    [
                        SNew(STextBlock)
                        .Text_Lambda([this]()
                        {
                            if (!GM.IsValid()) return FText::GetEmpty();
                            if (GM->bAudioMuted) return FText::FromString(TEXT("已静音（M 恢复）"));
                            return FText::FromString(FString::Printf(TEXT("电台：%s"), *GM->RadioName));
                        })
                        .Font(FReg12).ColorAndOpacity(Soft)
                    ]
                    + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right).Padding(FMargin(0.0f, 9.0f, 0.0f, 0.0f))
                    [
                        SNew(SBox)
                        .Visibility_Lambda([this]()
                        {
                            return (GM.IsValid() && GM->IsAiRaceFresh()) ? EVisibility::Collapsed : EVisibility::HitTestInvisible;
                        })
                        [ SNew(SCoastalMinimap).GameMode(GM) ]
                    ]
                ]

                // 3) 左下角：弯道提示与键帽
                + SOverlay::Slot().HAlign(HAlign_Left).VAlign(VAlign_Bottom).Padding(FMargin(34.0f, 0.0f, 0.0f, 28.0f))
                [
                    SAssignNew(Hints, SBorder).BorderImage(&Surfaces().HudPanel).Padding(FMargin(12.0f, 10.0f, 22.0f, 10.0f))
                    .Visibility_Lambda([this]()
                    {
                        if (!GM.IsValid() || GM->HudHintsOpacity <= 0.0f) return EVisibility::Collapsed;
                        if (GM->IsAiEvoFresh() || GM->IsAiRaceFresh() || GM->IsAiCoachFresh()) return EVisibility::Collapsed;
                        return EVisibility::HitTestInvisible;
                    })
                    [
                        SNew(SVerticalBox)
                        + SVerticalBox::Slot().AutoHeight()
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [ SNew(SBox).WidthOverride(3.5f).HeightOverride(18.0f)[ SNew(SBorder).BorderImage(WB).BorderBackgroundColor(Amber) ] ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(10.0f, 0.0f, 0.0f, 0.0f))
                            [
                                SNew(STextBlock)
                                .Text_Lambda([this]() { return FText::FromString(GM.IsValid() ? GM->EventTip : TEXT("入弯前刹车，出弯再加速。")); })
                                .Font(FReg14).ColorAndOpacity(White)
                            ]
                        ]
                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(2.0f, 10.0f, 0.0f, 6.0f))
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("W")) ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(8.0f, 0.0f, 22.0f, 0.0f))
                            [ SNew(STextBlock).Text(FText::FromString(TEXT("加速"))).Font(FReg14).ColorAndOpacity(Soft) ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("S")) ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(8.0f, 0.0f, 22.0f, 0.0f))
                            [ SNew(STextBlock).Text(FText::FromString(TEXT("刹车·倒车"))).Font(FReg14).ColorAndOpacity(Soft) ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("A")) ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(4.0f, 0.0f, 0.0f, 0.0f))[ MakeKeycap(TEXT("D")) ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(8.0f, 0.0f, 0.0f, 0.0f))
                            [ SNew(STextBlock).Text(FText::FromString(TEXT("转向"))).Font(FReg14).ColorAndOpacity(Soft) ]
                        ]
                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(2.0f, 2.0f, 0.0f, 0.0f))
                        [
                            SNew(STextBlock)
                            .Text_Lambda([this]()
                            {
                                const FString CamLbl = GM.IsValid() ? GM->GetCameraModeLabel() : TEXT("标准追车");
                                const TCHAR* Reset = GM.IsValid() && GM->RunMode == TEXT("career") ? TEXT("重赛") : TEXT("复位");
                                return FText::FromString(FString::Printf(
                                    TEXT("C 视角（%s）   V 后视   R %s   Q/E 倒/进挡   L 车灯   J 鸣笛   N 电台   B 切歌   M 静音   H 提示"), *CamLbl, Reset));
                            })
                            .Font(FReg12).ColorAndOpacity(Soft)
                        ]
                    ]
                ]

                // 3b) 顶部居中：切换视角与原地复位/受阻即时提示
                + SOverlay::Slot().HAlign(HAlign_Center).VAlign(VAlign_Top).Padding(FMargin(0.0f, 30.0f, 0.0f, 0.0f))
                [
                    SNew(SBorder)
                    .Visibility_Lambda([this]()
                    {
                        return GM.IsValid() && GM->IsHudToastVisible()
                            ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    .BorderImage(&Surfaces().HudPill)
                    .Padding(FMargin(18.0f, 8.0f))
                    [
                        SNew(STextBlock)
                        .Text_Lambda([this]()
                        {
                            if (!GM.IsValid()) return FText::GetEmpty();
                            return FText::FromString(GM->GetHudToastText());
                        })
                        .Font(FReg16)
                        .ColorAndOpacity(White)

                    ]
                ]

                // 3c) 左上角下方：AI 自动驾驶 / 示范采集 / DAgger 救车 / 试跑幽灵对比状态胶囊
                + SOverlay::Slot().HAlign(HAlign_Left).VAlign(VAlign_Top).Padding(FMargin(34.0f, 206.0f, 0.0f, 0.0f))
                [
                    SNew(SBorder)
                    .Visibility_Lambda([this]()
                    {
                        if (!GM.IsValid()) return EVisibility::Collapsed;
                        const bool bTrialActive = GM->bAiTrainingTrial && (GM->bAiDrivingEnabled || GM->IsAiGhostCompareFresh());
                        const bool bTrialManual = GM->bAiTrainingTrial && !GM->bAiDrivingEnabled && !GM->bAiDaggerCapturing;
                        const bool bShow = (GM->bAiDrivingEnabled && !GM->bAiTrainingTrial)
                            || bTrialActive || GM->bAiDemoRecording || GM->bAiDaggerCapturing || bTrialManual;
                        return bShow ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    .BorderImage(&Surfaces().HudPill)
                    .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                    {
                        if (GM.IsValid() && (GM->bAiDemoRecording || GM->bAiDaggerCapturing))
                        {
                            return FLinearColor(0.56f, 0.28f, 0.05f, 0.92f);
                        }
                        if (GM.IsValid() && GM->bAiTrainingTrial && !GM->bAiDrivingEnabled)
                        {
                            return FLinearColor(0.32f, 0.24f, 0.08f, 0.90f);
                        }
                        return FLinearColor(0.06f, 0.36f, 0.44f, 0.90f);
                    })
                    .Padding(FMargin(14.0f, 7.0f))
                    [
                        SNew(STextBlock)
                        .Text_Lambda([this]()
                        {
                            if (!GM.IsValid()) return FText::GetEmpty();
                            const int32 LiveFrames = GM->IsAiXrayFresh()
                                ? GM->AiXray.DaggerFrames
                                : (GM->IsAiGhostCompareFresh() ? GM->AiGhostCompare.DemoFrames : GM->AiDemoBufferedFrames);
                            if (GM->bAiDaggerCapturing)
                            {
                                return FText::FromString(FString::Printf(
                                    TEXT("救车纠偏采集中（已录 %d 帧）  [满 6 秒自动入库 · T 交还 AI · Esc 返回]"),
                                    LiveFrames));
                            }
                            if (GM->bAiDemoRecording)
                            {
                                return FText::FromString(FString::Printf(
                                    TEXT("人工示范录制中（已录 %d 帧）  [R 重拍 · Esc 暂停或返回工坊]"),
                                    LiveFrames));
                            }
                            if (GM->bAiTrainingTrial && !GM->bAiDrivingEnabled)
                            {
                                return FText::FromString(TEXT("人工接管驾驶中  [按 T 交还训练 AI · 按 Esc 暂停或返回工坊]"));
                            }
                            if (GM->bAiTrainingTrial && GM->IsAiGhostCompareFresh())
                            {
                                const FAiGhostCompareState& G = GM->AiGhostCompare;
                                FString GapTxt;
                                if (G.EndedFlag == 2)
                                {
                                    GapTxt = FString::Printf(TEXT("对手碰撞于 %.0fm"), G.EndedDistM);
                                }
                                else if (G.DeltaM >= 0.0f)
                                {
                                    GapTxt = FString::Printf(TEXT("领先 +%.1fm"), G.DeltaM);
                                }
                                else
                                {
                                    GapTxt = FString::Printf(TEXT("落后 %.1fm"), G.DeltaM);
                                }
                                return FText::FromString(FString::Printf(
                                    TEXT("对比 %s：%s   [A/D/S 救车 | Y 透视 | Esc 返回]"),
                                    *G.Label, *GapTxt));
                            }
                            const FString Lbl = GM->AiStatusLabel.IsEmpty() ? TEXT("AI自动驾驶") : GM->AiStatusLabel;
                            return FText::FromString(FString::Printf(TEXT("%s   [T 关闭 | Y 透视 | 转向或刹车随时接管]"), *Lbl));
                        })
                        .Font(FReg16)
                        .ColorAndOpacity(FLinearColor(0.84f, 0.98f, 1.0f, 1.0f))
                    ]
                ]

                // 3e) 顶部居中：智驾仿真平台实时算法/预测/传感器调试浮条（仅收到 ADSHUD 时显示）
                + SOverlay::Slot().HAlign(HAlign_Center).VAlign(VAlign_Top).Padding(FMargin(0.0f, 24.0f, 0.0f, 0.0f))
                [
                    SNew(SBorder).BorderImage(&Surfaces().HudPanel).Padding(FMargin(16.0f, 8.0f))
                    .Visibility_Lambda([this]()
                    {
                        return (GM.IsValid() && GM->RacePhaseCode == 2 && GM->AdsHud.bActive)
                            ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    [
                        SNew(STextBlock)
                        .Text_Lambda([this]()
                        {
                            if (!GM.IsValid() || !GM->AdsHud.bActive) return FText::GetEmpty();
                            const FString TtcStr = GM->AdsHud.MinTtc >= 50.0f
                                ? TEXT("安全")
                                : FString::Printf(TEXT("%.1fs"), GM->AdsHud.MinTtc);
                            return FText::FromString(FString::Printf(
                                TEXT("ADS | %s | %s | 感知 %s | TTC %s | Jerk %.1f"),
                                *GM->AdsHud.AgentName, *GM->AdsHud.Behavior, *GM->AdsHud.SensorMode,
                                *TtcStr, GM->AdsHud.LatJerk));
                        })
                        .Font(FReg16)
                        .ColorAndOpacity(FLinearColor(0.32f, 0.96f, 0.72f, 1.0f))
                    ]
                ]

                // 3f) 顶部居中：四季山海长廊动态季节与实时气象浮条（仅在 four-seasons 驾驶时展示）
                + SOverlay::Slot().HAlign(HAlign_Center).VAlign(VAlign_Top).Padding(FMargin(0.0f, 22.0f, 0.0f, 0.0f))
                [
                    SNew(SBorder).BorderImage(&Surfaces().HudPill).Padding(FMargin(16.0f, 7.0f))
                    .Visibility_Lambda([this]()
                    {
                        if (!GM.IsValid() || GM->RacePhaseCode != 2) return EVisibility::Collapsed;
                        if (!GM->WeatherState.bActive || GM->AdsHud.bActive || GM->IsHudToastVisible())
                        {
                            return EVisibility::Collapsed;
                        }
                        return EVisibility::HitTestInvisible;
                    })
                    [
                        SNew(SHorizontalBox)
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                        [
                            SNew(STextBlock)
                            .Text_Lambda([this]()
                            {
                                if (!GM.IsValid() || !GM->WeatherState.bActive) return FText::GetEmpty();
                                return FText::FromString(GM->WeatherState.Label);
                            })
                            .Font(FontHudBold(14.5f))
                            .ColorAndOpacity_Lambda([this]() -> FSlateColor
                            {
                                if (!GM.IsValid()) return Amber;
                                switch (GM->WeatherState.ChapterIndex)
                                {
                                case 0: return FLinearColor::FromSRGBColor(FColor(255, 178, 206, 255)); // 春樱粉
                                case 1: return FLinearColor::FromSRGBColor(FColor(126, 236, 172, 255)); // 夏翠绿
                                case 2: return FLinearColor::FromSRGBColor(FColor(255, 174, 82, 255));  // 烈日夕阳橙金
                                case 3: return FLinearColor::FromSRGBColor(FColor(138, 212, 255, 255)); // 雷暴电弧青
                                case 4: return FLinearColor::FromSRGBColor(FColor(255, 198, 76, 255));  // 金秋落叶黄
                                default: return FLinearColor::FromSRGBColor(FColor(210, 232, 255, 255)); // 凛冬霜雪白蓝
                                }
                            })
                        ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(12.0f, 0.0f))
                        [
                            SNew(STextBlock)
                            .Text_Lambda([this]()
                            {
                                if (!GM.IsValid() || !GM->WeatherState.bActive) return FText::GetEmpty();
                                const TCHAR* Surf = GM->WeatherState.RainIntensity > 0.35f ? TEXT("暴雨湿滑")
                                    : (GM->WeatherState.SnowCoverage > 0.45f ? TEXT("霜雪路面") : TEXT("干爽抓地"));
                                return FText::FromString(FString::Printf(TEXT("%s  μ %.2f"), Surf, GM->WeatherState.AsphaltMu));
                            })
                            .Font(FontHudRegular(12.5f))
                            .ColorAndOpacity(Soft)
                        ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 12.0f, 0.0f))
                        [
                            SNew(STextBlock)
                            .Text_Lambda([this]()
                            {
                                if (!GM.IsValid()) return FText::GetEmpty();
                                return FText::FromString(FString::Printf(TEXT("L 车灯:%s"), *GM->GetHeadlightStatusLabel()));
                            })
                            .Font(FontHudRegular(12.0f))
                            .ColorAndOpacity_Lambda([this]() -> FSlateColor
                            {
                                return (GM.IsValid() && GM->bHeadlightsLit)
                                    ? FLinearColor::FromSRGBColor(FColor(255, 226, 138, 255))
                                    : DarkSub;
                            })
                        ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                        [
                            SNew(STextBlock)
                            .Text(FText::FromString(TEXT("K 切换天时")))
                            .Font(FontHudRegular(12.0f))
                            .ColorAndOpacity(DarkSub)
                        ]
                    ]
                ]

                // 3d) 右中侧：AI 脑内透视（X-Ray）实时感知、神经网络出力与单步奖励拆分
                + SOverlay::Slot().HAlign(HAlign_Right).VAlign(VAlign_Center).Padding(FMargin(0.0f, 96.0f, 34.0f, 0.0f))
                [
                    SNew(SBox).WidthOverride(308.0f)
                    .Visibility_Lambda([this]()
                    {
                        return (GM.IsValid() && GM->RacePhaseCode == 2 && GM->IsAiXrayFresh() && !GM->IsAiRaceFresh())
                            ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    [
                        SNew(SBorder).BorderImage(&Surfaces().HudPanel).Padding(FMargin(14.0f, 10.0f))
                        [
                            SNew(SVerticalBox)
                            + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.0f, 0.0f, 8.0f, 0.0f)
                                [
                                    SNew(SBox).WidthOverride(3.5f).HeightOverride(16.0f)
                                    [
                                        SNew(SBorder).BorderImage(WB)
                                        .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                                        {
                                            return (GM.IsValid() && GM->AiXray.ModeFlag == 2)
                                                ? Amber : FLinearColor::FromSRGBColor(FColor(88, 222, 209));
                                        })
                                    ]
                                ]
                                + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center).Padding(0.0f, 0.0f, 10.0f, 0.0f)
                                [
                                    SNew(STextBlock)
                                    .OverflowPolicy(ETextOverflowPolicy::Ellipsis)
                                    .Text_Lambda([this]()
                                    {
                                        if (!GM.IsValid()) return FText::GetEmpty();
                                        return FText::FromString(FString::Printf(TEXT("AI 透视 | %s"), *GM->AiXray.Label));
                                    })
                                    .Font(FBold14).ColorAndOpacity(White)
                                ]
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                [
                                    SNew(STextBlock)
                                    .Text_Lambda([this]()
                                    {
                                        return FText::FromString(FString::Printf(TEXT("μ %.2f"), GM.IsValid() ? GM->AiXray.AsphaltMu : 1.0f));
                                    })
                                    .Font(FNum13).ColorAndOpacity(Amber)
                                ]
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                            [
                                SNew(STextBlock)
                                .Text_Lambda([this]()
                                {
                                    if (!GM.IsValid()) return FText::GetEmpty();
                                    const float Ttc = GM->AiXray.MinTtc;
                                    const FString TtcStr = Ttc > 15.0f ? TEXT("安全") : FString::Printf(TEXT("%.1f s"), Ttc);
                                    return FText::FromString(FString::Printf(
                                        TEXT("转向 %+.2f  纵控 %+.2f  TTC %s"),
                                        GM->AiXray.Steer, GM->AiXray.Accel, *TtcStr));
                                })
                                .Font(FReg12).ColorAndOpacity(Soft)
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                [
                                    SNew(SBorder).BorderImage(WB).Padding(FMargin(4.0f, 3.0f)).HAlign(HAlign_Center)
                                    .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                                    {
                                        const float G = GM.IsValid() ? GM->AiXray.FrontGaps[0] : 180.0f;
                                        return G < 25.0f ? FLinearColor(0.75f, 0.16f, 0.14f, 0.85f)
                                            : (G < 60.0f ? FLinearColor(0.72f, 0.45f, 0.08f, 0.80f) : FLinearColor(0.10f, 0.24f, 0.28f, 0.78f));
                                    })
                                    [
                                        SNew(STextBlock).Font(FReg12).ColorAndOpacity(White)
                                        .Text_Lambda([this]()
                                        {
                                            const float G = GM.IsValid() ? GM->AiXray.FrontGaps[0] : 180.0f;
                                            return FText::FromString(G >= 175.0f ? TEXT("左道 空") : FString::Printf(TEXT("左 %.0fm"), G));
                                        })
                                    ]
                                ]
                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                [
                                    SNew(SBorder).BorderImage(WB).Padding(FMargin(4.0f, 3.0f)).HAlign(HAlign_Center)
                                    .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                                    {
                                        const float G = GM.IsValid() ? GM->AiXray.FrontGaps[1] : 180.0f;
                                        return G < 25.0f ? FLinearColor(0.75f, 0.16f, 0.14f, 0.85f)
                                            : (G < 60.0f ? FLinearColor(0.72f, 0.45f, 0.08f, 0.80f) : FLinearColor(0.10f, 0.24f, 0.28f, 0.78f));
                                    })
                                    [
                                        SNew(STextBlock).Font(FReg12).ColorAndOpacity(White)
                                        .Text_Lambda([this]()
                                        {
                                            const float G = GM.IsValid() ? GM->AiXray.FrontGaps[1] : 180.0f;
                                            return FText::FromString(G >= 175.0f ? TEXT("中道 空") : FString::Printf(TEXT("中 %.0fm"), G));
                                        })
                                    ]
                                ]
                                + SHorizontalBox::Slot().FillWidth(1.0f)
                                [
                                    SNew(SBorder).BorderImage(WB).Padding(FMargin(4.0f, 3.0f)).HAlign(HAlign_Center)
                                    .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                                    {
                                        const float G = GM.IsValid() ? GM->AiXray.FrontGaps[2] : 180.0f;
                                        return G < 25.0f ? FLinearColor(0.75f, 0.16f, 0.14f, 0.85f)
                                            : (G < 60.0f ? FLinearColor(0.72f, 0.45f, 0.08f, 0.80f) : FLinearColor(0.10f, 0.24f, 0.28f, 0.78f));
                                    })
                                    [
                                        SNew(STextBlock).Font(FReg12).ColorAndOpacity(White)
                                        .Text_Lambda([this]()
                                        {
                                            const float G = GM.IsValid() ? GM->AiXray.FrontGaps[2] : 180.0f;
                                            return FText::FromString(G >= 175.0f ? TEXT("右道 空") : FString::Printf(TEXT("右 %.0fm"), G));
                                        })
                                    ]
                                ]
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 2.0f, 0.0f, 4.0f)
                            [
                                SNew(STextBlock)
                                .Text_Lambda([this]()
                                {
                                    if (!GM.IsValid()) return FText::GetEmpty();
                                    return FText::FromString(FString::Printf(
                                        TEXT("单步奖 速%+.2f 安%+.2f 道%+.2f 顺%+.2f"),
                                        GM->AiXray.RewardTerms[0], GM->AiXray.RewardTerms[1],
                                        GM->AiXray.RewardTerms[2], GM->AiXray.RewardTerms[3]));
                                })
                                .Font(FReg12).ColorAndOpacity(FLinearColor(0.76f, 0.90f, 0.95f))
                            ]
                            + SVerticalBox::Slot().AutoHeight()
                            [
                                SNew(STextBlock)
                                .Text_Lambda([this]()
                                {
                                    if (!GM.IsValid()) return FText::GetEmpty();
                                    if (GM->bAiDaggerCapturing)
                                    {
                                        return FText::FromString(FString::Printf(TEXT("已采集 %d 帧救车 | T 交还 AI | Esc 暂停或返回"), GM->AiXray.DaggerFrames));
                                    }
                                    if (GM->AiXray.ModeFlag == 2)
                                    {
                                        return FText::FromString(FString::Printf(TEXT("已采集 %d 帧示范 | Esc 暂停或返回工坊"), GM->AiXray.DaggerFrames));
                                    }
                                    return FText::FromString(TEXT("按 Y 隐藏透视 | 转向或刹车随时接管示教"));
                                })
                                .Font(FReg12).ColorAndOpacity(DarkSub)
                            ]
                        ]
                    ]
                ]

                // 3f) 顶部居中：3D 同屏群车演化数字仪表条 + 底部键帽控制条
                + SOverlay::Slot().HAlign(HAlign_Center).VAlign(VAlign_Top).Padding(FMargin(0.0f, 22.0f, 0.0f, 0.0f))
                [
                    SNew(SBorder).BorderImage(&Surfaces().HudPanel).Padding(FMargin(18.0f, 10.0f))
                    .Visibility_Lambda([this]()
                    {
                        return (GM.IsValid() && GM->RacePhaseCode == 2 && GM->IsAiEvoFresh())
                            ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    [
                        SNew(SVerticalBox)
                        + SVerticalBox::Slot().AutoHeight()
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.0f, 0.0f, 10.0f, 0.0f)
                            [
                                SNew(SBorder).BorderImage(&Surfaces().TintedPill).BorderBackgroundColor(Amber).Padding(FMargin(10.0f, 3.0f))
                                [
                                    SNew(STextBlock).Font(FBold14).ColorAndOpacity(Ink)
                                    .Text_Lambda([this]()
                                    {
                                        return FText::FromString(FString::Printf(TEXT("GEN %d"), GM.IsValid() ? GM->AiEvoHud.Generation : 1));
                                    })
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.0f, 0.0f, 14.0f, 0.0f)
                            [
                                SNew(SBorder).BorderImage(&Surfaces().Keycap).Padding(FMargin(8.0f, 3.0f))
                                [
                                    SNew(STextBlock).Font(FBold14).ColorAndOpacity(White)
                                    .Text_Lambda([this]()
                                    {
                                        return FText::FromString(FString::Printf(TEXT("%.0fx"), GM.IsValid() ? GM->AiEvoHud.SpeedMult : 2.0));
                                    })
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.0f, 0.0f, 14.0f, 0.0f)
                            [
                                SNew(SVerticalBox)
                                + SVerticalBox::Slot().AutoHeight()
                                [
                                    SNew(STextBlock).Font(FReg12).ColorAndOpacity(Soft)
                                    .Text_Lambda([this]()
                                    {
                                        if (!GM.IsValid()) return FText::GetEmpty();
                                        return FText::FromString(FString::Printf(TEXT("存活 %d / %d"), GM->AiEvoHud.Alive, GM->AiEvoHud.Total));
                                    })
                                ]
                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 3.0f, 0.0f, 0.0f)
                                [
                                    SNew(SBox).WidthOverride(86.0f).HeightOverride(4.0f)
                                    [
                                        SNew(SProgressBar).Style(&AtelierBarStyle())
                                        .FillColorAndOpacity(FLinearColor(0.18f, 0.90f, 0.86f, 1.0f))
                                        .Percent_Lambda([this]() -> TOptional<float>
                                        {
                                            if (!GM.IsValid() || GM->AiEvoHud.Total <= 0) return 0.0f;
                                            return FMath::Clamp(float(GM->AiEvoHud.Alive) / float(GM->AiEvoHud.Total), 0.0f, 1.0f);
                                        })
                                    ]
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.0f, 0.0f, 10.0f, 0.0f)
                            [
                                SNew(STextBlock).Font(FNum24).ColorAndOpacity(White)
                                .Text_Lambda([this]()
                                {
                                    if (!GM.IsValid()) return FText::FromString(TEXT("0m"));
                                    const double BestShowM = FMath::Max(GM->AiEvoHud.LeadM, GM->AiEvoHud.RecordM);
                                    return FText::FromString(FString::Printf(TEXT("%.0fm"), BestShowM));
                                })
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [
                                SNew(STextBlock).Font(FBold14)
                                .ColorAndOpacity_Lambda([this]() -> FSlateColor
                                {
                                    return (GM.IsValid() && GM->AiEvoHud.bChallengeCleared)
                                        ? FLinearColor(0.24f, 0.96f, 0.56f, 1.0f)
                                        : FLinearColor(0.32f, 0.94f, 0.86f, 1.0f);
                                })
                                .Text_Lambda([this]()
                                {
                                    if (!GM.IsValid()) return FText::GetEmpty();
                                    if (GM->AiEvoHud.bChallengeCleared) return FText::FromString(TEXT("已通关"));
                                    if (GM->AiEvoHud.DeltaM > 1.0) return FText::FromString(FString::Printf(TEXT("+%.0fm"), GM->AiEvoHud.DeltaM));
                                    return FText::FromString(FString::Printf(TEXT("/ %.0fm"), GM->AiEvoHud.TargetM));
                                })
                            ]
                        ]
                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 5.0f, 0.0f, 0.0f)
                        [
                            SNew(STextBlock)
                            .Text_Lambda([this]()
                            {
                                return GM.IsValid() ? FText::FromString(GM->AiEvoHud.Banner) : FText::GetEmpty();
                            })
                            .Font(FReg12).ColorAndOpacity(Soft)
                        ]
                    ]
                ]
                + SOverlay::Slot().HAlign(HAlign_Center).VAlign(VAlign_Bottom).Padding(FMargin(0.0f, 0.0f, 0.0f, 26.0f))
                [
                    SNew(SBorder).BorderImage(&Surfaces().HudPill).Padding(FMargin(14.0f, 7.0f))
                    .Visibility_Lambda([this]()
                    {
                        return (GM.IsValid() && GM->RacePhaseCode == 2 && GM->IsAiEvoFresh())
                            ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    [
                        SNew(SHorizontalBox)
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("1/2/3")) ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 14.0f, 0.0f)[ SNew(STextBlock).Text(FText::FromString(TEXT("倍速"))).Font(FReg12).ColorAndOpacity(Soft) ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("Space")) ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 14.0f, 0.0f)
                        [
                            SNew(STextBlock).Font(FReg12).ColorAndOpacity(Soft)
                            .Text_Lambda([this]() { return FText::FromString((GM.IsValid() && GM->AiEvoHud.bPaused) ? TEXT("继续") : TEXT("暂停")); })
                        ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("C")) ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 14.0f, 0.0f)[ SNew(STextBlock).Text(FText::FromString(TEXT("航拍视角"))).Font(FReg12).ColorAndOpacity(Soft) ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("Esc")) ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 0.0f, 0.0f)[ SNew(STextBlock).Text(FText::FromString(TEXT("收兵保存"))).Font(FReg12).ColorAndOpacity(Amber) ]
                    ]
                ]

                // 3g) 6 车 AI 锦标赛：顶部战报 + 右上 F1 实时排名榜 + 底部键帽导播条
                + SOverlay::Slot().HAlign(HAlign_Center).VAlign(VAlign_Top).Padding(FMargin(0.0f, 22.0f, 0.0f, 0.0f))
                [
                    SNew(SBorder).BorderImage(&Surfaces().HudPanel).Padding(FMargin(18.0f, 9.0f))
                    .Visibility_Lambda([this]()
                    {
                        return (GM.IsValid() && GM->RacePhaseCode == 2 && GM->IsAiRaceFresh())
                            ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    [
                        SNew(SVerticalBox)
                        + SVerticalBox::Slot().AutoHeight()
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.0f, 0.0f, 10.0f, 0.0f)
                            [
                                SNew(SBorder).BorderImage(&Surfaces().TintedPill).BorderBackgroundColor(Amber).Padding(FMargin(10.0f, 2.5f))
                                [ SNew(STextBlock).Text(FText::FromString(TEXT("AI GRAND PRIX"))).Font(FBold14).ColorAndOpacity(Ink) ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [
                                SNew(STextBlock)
                                .Text_Lambda([this]()
                                {
                                    if (!GM.IsValid()) return FText::GetEmpty();
                                    return FText::FromString(FString::Printf(
                                        TEXT("%s  |  %.1fs  |  %.0fm"),
                                        *GM->AiRaceHud.ScenarioName, GM->AiRaceHud.ElapsedS, GM->AiRaceHud.TargetM));
                                })
                                .Font(FBold16).ColorAndOpacity(White)
                            ]
                        ]
                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 4.0f, 0.0f, 0.0f)
                        [
                            SNew(STextBlock)
                            .Text_Lambda([this]()
                            {
                                return GM.IsValid() ? FText::FromString(GM->AiRaceHud.Banner) : FText::GetEmpty();
                            })
                            .Font(FReg12).ColorAndOpacity(Soft)
                        ]
                    ]
                ]
                + SOverlay::Slot().HAlign(HAlign_Right).VAlign(VAlign_Top).Padding(FMargin(0.0f, 96.0f, 34.0f, 0.0f))
                [
                    SNew(SBox).WidthOverride(304.0f)
                    .Visibility_Lambda([this]()
                    {
                        return (GM.IsValid() && GM->RacePhaseCode == 2 && GM->IsAiRaceFresh())
                            ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    [
                        SNew(SBorder).BorderImage(&Surfaces().HudPanel).Padding(FMargin(12.0f, 10.0f))
                        [
                            SNew(SVerticalBox)
                            + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().FillWidth(1.0f)
                                [
                                    SNew(STextBlock)
                                    .Text_Lambda([this]()
                                    {
                                        return GM.IsValid() && GM->AiRaceHud.bFinished
                                            ? FText::FromString(TEXT("最终冲线排名"))
                                            : FText::FromString(TEXT("实时名次"));
                                    })
                                    .Font(FBold14).ColorAndOpacity(Amber)
                                ]
                                + SHorizontalBox::Slot().AutoWidth()
                                [
                                    SNew(STextBlock).Text(FText::FromString(TEXT("差距  /  KM/H"))).Font(FReg12).ColorAndOpacity(DarkSub)
                                ]
                            ]
                            + SVerticalBox::Slot().AutoHeight()
                            [
                                GpStandingsRows
                            ]
                        ]
                    ]
                ]
                + SOverlay::Slot().HAlign(HAlign_Center).VAlign(VAlign_Bottom).Padding(FMargin(0.0f, 0.0f, 0.0f, 26.0f))
                [
                    SNew(SBorder).BorderImage(&Surfaces().HudPill).Padding(FMargin(14.0f, 7.0f))
                    .Visibility_Lambda([this]()
                    {
                        return (GM.IsValid() && GM->RacePhaseCode == 2 && GM->IsAiRaceFresh())
                            ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    [
                        SNew(SHorizontalBox)
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.0f, 0.0f, 14.0f, 0.0f)
                        [
                            SNew(STextBlock).Font(FBold14).ColorAndOpacity(Amber)
                            .Text_Lambda([this]() { return GM.IsValid() ? FText::FromString(GM->AiRaceHud.FocusLabel) : FText::GetEmpty(); })
                        ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("Tab")) ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 12.0f, 0.0f)[ SNew(STextBlock).Text(FText::FromString(TEXT("切车手"))).Font(FReg12).ColorAndOpacity(Soft) ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("1/2/3")) ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 12.0f, 0.0f)[ SNew(STextBlock).Text(FText::FromString(TEXT("倍速"))).Font(FReg12).ColorAndOpacity(Soft) ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("C")) ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 12.0f, 0.0f)[ SNew(STextBlock).Text(FText::FromString(TEXT("视角"))).Font(FReg12).ColorAndOpacity(Soft) ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("Esc")) ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 0.0f, 0.0f)[ SNew(STextBlock).Text(FText::FromString(TEXT("结束"))).Font(FReg12).ColorAndOpacity(Soft) ]
                    ]
                ]

                // 3h) 底部居中：赛道实时带教与 B-Spec 键帽指令条
                + SOverlay::Slot().HAlign(HAlign_Center).VAlign(VAlign_Bottom).Padding(FMargin(0.0f, 0.0f, 0.0f, 26.0f))
                [
                    SNew(SBorder).BorderImage(&Surfaces().HudPanel).Padding(FMargin(16.0f, 9.0f))
                    .Visibility_Lambda([this]()
                    {
                        return (GM.IsValid() && GM->RacePhaseCode == 2 && GM->IsAiCoachFresh() && !GM->IsAiEvoFresh() && !GM->IsAiRaceFresh())
                            ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    [
                        SNew(SVerticalBox)
                        + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Center).Padding(0.0f, 0.0f, 0.0f, 6.0f)
                        [
                            SNew(STextBlock)
                            .Text_Lambda([this]()
                            {
                                if (!GM.IsValid()) return FText::GetEmpty();
                                if (GM->AiCoachHud.bInplaceTeaching)
                                {
                                    return FText::FromString(FString::Printf(
                                        TEXT("原地示范中 · 已采 %d 帧（按 Space 当场学会并复现）"),
                                        GM->AiCoachHud.BufferedFrames));
                                }
                                return FText::FromString(FString::Printf(
                                    TEXT("AI 意图：%s"),
                                    *GM->AiCoachHud.Intent));
                            })
                            .Font(FBold14)
                            .ColorAndOpacity_Lambda([this]() -> FSlateColor
                            {
                                return (GM.IsValid() && GM->AiCoachHud.bInplaceTeaching)
                                    ? Amber : FLinearColor(0.32f, 0.96f, 0.88f, 1.0f);
                            })
                        ]
                        + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Center)
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("1-4")) ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 14.0f, 0.0f)[ SNew(STextBlock).Text(FText::FromString(TEXT("稳健/巡航/提速/超车"))).Font(FReg12).ColorAndOpacity(Soft) ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("G/B")) ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 14.0f, 0.0f)[ SNew(STextBlock).Text(FText::FromString(TEXT("夸奖/纠错"))).Font(FReg12).ColorAndOpacity(Soft) ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("F")) ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 12.0f, 0.0f)[ SNew(STextBlock).Text(FText::FromString(TEXT("原地示范"))).Font(FReg12).ColorAndOpacity(Amber) ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ MakeKeycap(TEXT("Space")) ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 0.0f, 0.0f)[ SNew(STextBlock).Text(FText::FromString(TEXT("立即复现"))).Font(FReg12).ColorAndOpacity(White) ]
                        ]
                    ]
                ]

                // 4) 右下角：无底盒悬浮速度表 + 琥珀挡位胶囊 + 22 段 RPM + ABS/TCS/ESC
                + SOverlay::Slot().HAlign(HAlign_Right).VAlign(VAlign_Bottom).Padding(FMargin(0.0f, 0.0f, 34.0f, 28.0f))
                [
                    SNew(SVerticalBox)
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        SNew(SHorizontalBox)
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Bottom)
                        [
                            SNew(STextBlock)
                            .Text_Lambda([this]()
                            {
                                if (!GM.IsValid()) return FText::FromString(TEXT("000"));
                                const double Val = GM->bUseMph ? (GM->CarSpeedKph * 0.62137119) : GM->CarSpeedKph;
                                return FText::FromString(FString::Printf(TEXT("%03.0f"), FMath::Abs(Val)));
                            })
                            .Font(FNum58).ColorAndOpacity(White)
                        ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Bottom).Padding(FMargin(8.0f, 0.0f, 14.0f, 10.0f))
                        [
                            SNew(STextBlock)
                            .Text_Lambda([this]() { return FText::FromString((GM.IsValid() && GM->bUseMph) ? TEXT("mph") : TEXT("km/h")); })
                            .Font(FReg16).ColorAndOpacity(Soft)
                        ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Bottom).Padding(FMargin(0.0f, 0.0f, 0.0f, 6.0f))
                        [
                            SNew(SVerticalBox)
                            + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right)
                            [
                                SNew(SBox).MinDesiredWidth(54.0f).HeightOverride(34.0f)
                                [
                                    SNew(SBorder).BorderImage(&Surfaces().TintedPill).HAlign(HAlign_Center).VAlign(VAlign_Center)
                                    .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                                    {
                                        if (!GM.IsValid() || GM->CarRpm < 6350.0 || GM->CarGear <= 0) return Amber;
                                        const float Pulse = 0.5f + 0.5f * float(FMath::Sin(GM->GetHudTime() * 6.0 * 2.0 * PI));
                                        return FMath::Lerp(Amber, Red, Pulse);
                                    })
                                    [
                                        SNew(STextBlock)
                                        .Text_Lambda([this]()
                                        {
                                            if (!GM.IsValid()) return FText::FromString(TEXT("D1"));
                                            if (GM->CarGear < 0) return FText::FromString(TEXT("R"));
                                            if (GM->CarGear == 0) return FText::FromString(TEXT("N"));
                                            return FText::FromString(FString::Printf(TEXT("D%d"), GM->CarGear));
                                        })
                                        .Font(FGear).ColorAndOpacity(Ink)
                                    ]
                                ]
                            ]
                            + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right).Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                            [
                                SNew(STextBlock)
                                .Text_Lambda([this]() { return FText::FromString(FString::Printf(TEXT("%.0f rpm"), GM.IsValid() ? GM->CarRpm : 900.0)); })
                                .Font(FNum13).ColorAndOpacity(Soft)
                            ]
                        ]
                    ]
                    + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right).Padding(FMargin(0.0f, 4.0f, 2.5f, 0.0f))
                    [ RpmBar ]
                    + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right).Padding(FMargin(0.0f, 5.0f, 2.5f, 0.0f))
                    [ MakePedal(Amber, false) ]
                    + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right).Padding(FMargin(0.0f, 3.0f, 2.5f, 8.0f))
                    [ MakePedal(Red, true) ]
                    + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right)
                    [
                        SNew(SHorizontalBox)
                        + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(0.0f, 0.0f, 46.0f, 0.0f))[ MakeAssist(TEXT("ABS"), 0, 1) ]
                        + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(0.0f, 0.0f, 46.0f, 0.0f))[ MakeAssist(TEXT("TCS"), 2, 3) ]
                        + SHorizontalBox::Slot().AutoWidth()[ MakeAssist(TEXT("ESC"), 4, 5) ]
                    ]
                ]

                // 5) 中央发车 3-2-1 倒计时
                + SOverlay::Slot().HAlign(HAlign_Center).VAlign(VAlign_Center)
                [
                    SNew(STextBlock)
                    .Visibility_Lambda([this]()
                    {
                        return (GM.IsValid() && GM->RacePhaseCode == 1 && GM->CountdownNumber > 0)
                            ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    .Text_Lambda([this]() { return FText::FromString(FString::Printf(TEXT("%d"), GM.IsValid() ? GM->CountdownNumber : 0)); })
                    .Font(FCount).ColorAndOpacity(Amber)
                ]
            ];
        }

        virtual void Tick(const FGeometry& Geometry, double CurrentTime, float DeltaTime) override
        {
            SCompoundWidget::Tick(Geometry, CurrentTime, DeltaTime);
            if (GM.IsValid())
            {
                Hints->SetRenderOpacity(FMath::SmoothStep(0.0f, 1.0f, GM->HudHintsOpacity));
            }
        }

    private:
        TWeakObjectPtr<ACareerBridgeGameMode> GM;
        TSharedPtr<SBorder> Hints;
    };

    /** 车库 3D 展示舞台交互层：支持鼠标左/右键按住拖拽 360° 连续旋转与仰角微调、滚轮缩放、双击重置。 */
    class SGarageOrbitCanvas : public SCompoundWidget
    {
    public:
        SLATE_BEGIN_ARGS(SGarageOrbitCanvas) {}
            SLATE_ARGUMENT(TWeakObjectPtr<ACareerBridgeGameMode>, GameMode)
        SLATE_END_ARGS()

        void Construct(const FArguments& InArgs)
        {
            GM = InArgs._GameMode;
            ChildSlot[ SNullWidget::NullWidget ];
        }

        virtual FReply OnMouseButtonDown(const FGeometry& MyGeometry, const FPointerEvent& MouseEvent) override
        {
            const FKey Btn = MouseEvent.GetEffectingButton();
            if (Btn == EKeys::LeftMouseButton || Btn == EKeys::RightMouseButton)
            {
                bDragging = true;
                LastScreenPos = MouseEvent.GetScreenSpacePosition();
                return FReply::Handled().CaptureMouse(SharedThis(this));
            }
            return FReply::Unhandled();
        }

        virtual FReply OnMouseMove(const FGeometry& MyGeometry, const FPointerEvent& MouseEvent) override
        {
            if (bDragging && HasMouseCapture())
            {
                const FVector2D CurPos = MouseEvent.GetScreenSpacePosition();
                const FVector2D Delta = CurPos - LastScreenPos;
                LastScreenPos = CurPos;
                if (GM.IsValid())
                {
                    GM->DragGarageCamera(double(Delta.X) * 0.36, double(Delta.Y) * 0.16);
                }
                return FReply::Handled();
            }
            return FReply::Unhandled();
        }

        virtual FReply OnMouseButtonUp(const FGeometry& MyGeometry, const FPointerEvent& MouseEvent) override
        {
            if (bDragging)
            {
                bDragging = false;
                return FReply::Handled().ReleaseMouseCapture();
            }
            return FReply::Unhandled();
        }

        virtual void OnMouseCaptureLost(const FCaptureLostEvent& CaptureLostEvent) override
        {
            bDragging = false;
        }

        virtual FReply OnMouseWheel(const FGeometry& MyGeometry, const FPointerEvent& MouseEvent) override
        {
            if (GM.IsValid())
            {
                GM->ZoomGarageCamera(-double(MouseEvent.GetWheelDelta()) * 48.0);
                return FReply::Handled();
            }
            return FReply::Unhandled();
        }

        virtual FReply OnMouseButtonDoubleClick(const FGeometry& InMyGeometry, const FPointerEvent& InMouseEvent) override
        {
            if (InMouseEvent.GetEffectingButton() == EKeys::LeftMouseButton && GM.IsValid())
            {
                GM->ResetGarageCamera();
                return FReply::Handled();
            }
            return FReply::Unhandled();
        }

        virtual FCursorReply OnCursorQuery(const FGeometry& MyGeometry, const FPointerEvent& CursorEvent) const override
        {
            return FCursorReply::Cursor(bDragging ? EMouseCursor::GrabHandClosed : EMouseCursor::GrabHand);
        }

    private:
        TWeakObjectPtr<ACareerBridgeGameMode> GM;
        bool bDragging = false;
        FVector2D LastScreenPos = FVector2D::ZeroVector;
    };

    /** 全站 6 站落日海岸工坊界面（零重复控件、零开发文案、完整键鼠交互）。 */
    class SCoastalAtelierScreens : public SCompoundWidget
    {
    public:
        SLATE_BEGIN_ARGS(SCoastalAtelierScreens) {}
            SLATE_ARGUMENT(TWeakObjectPtr<ACareerBridgeGameMode>, GameMode)
        SLATE_END_ARGS()

        void Construct(const FArguments& InArgs)
        {
            GM = InArgs._GameMode;

            ChildSlot
            [
                SNew(SOverlay)
                .Visibility_Lambda([this]()
                {
                    if (!GM.IsValid() || GM->ShotStation >= 0.0 || GM->bLiveGameHost)
                    {
                        return EVisibility::Collapsed;
                    }
                    return (GM->RacePhaseCode == 0 || GM->RacePhaseCode == 3 || GM->RacePhaseCode == 4)
                        ? EVisibility::Visible
                        : EVisibility::Collapsed;
                })

                + SOverlay::Slot()[ BuildHomeScreen() ]
                + SOverlay::Slot()[ BuildCareerBoardScreen() ]
                + SOverlay::Slot()[ BuildCareerBriefScreen() ]
                + SOverlay::Slot()[ BuildMapSelectScreen() ]
                + SOverlay::Slot()[ BuildEndlessHighwayScreen() ]
                + SOverlay::Slot()[ BuildAiTrainingScreen() ]
                + SOverlay::Slot()[ BuildGarageScreen() ]
                + SOverlay::Slot()[ BuildSettingsScreen() ]
                + SOverlay::Slot()[ BuildPauseScreen() ]
                + SOverlay::Slot()[ BuildResultsScreen() ]
            ];

            RebuildDynamicWidgets();
        }

        virtual void Tick(const FGeometry& AllottedGeometry, const double InCurrentTime, const float InDeltaTime) override
        {
            SCompoundWidget::Tick(AllottedGeometry, InCurrentTime, InDeltaTime);
            if (!GM.IsValid() || CachedRevision == GM->StateRevision)
            {
                return;
            }
            // 驾驶/倒计时期间不重建隐藏菜单控件，彻底消除行驶中的 Slate 布局卡顿
            if (GM->RacePhaseCode == 1 || GM->RacePhaseCode == 2)
            {
                return;
            }
            RebuildDynamicWidgets();
        }

    private:
        TWeakObjectPtr<ACareerBridgeGameMode> GM;
        uint32 CachedRevision = 0xFFFFFFFF;
        FString CachedMiniCarId;
        FString CachedEvPhotoId;
        FString CachedBoardKey;
        FString CachedBriefEvId;
        FString CachedMapPhotoId;
        FString CachedMapsKey;
        FString CachedEndlessPhotoId;
        int32 CachedCarsCount = -1;
        int32 CachedPaintsCount = -1;
        int32 CachedPartsCount = -1;
        int32 CachedSetupGroupsCount = -1;
        FString CachedSetupGroupKey;
        bool bSpecsBuilt = false;
        int32 CachedSettingsCat = -1;
        int32 CachedGarageSubTab = 0;

        TSharedPtr<SVerticalBox> BoardEventsBox;
        TSharedPtr<SBox> BoardPreviewPhotoHost;
        TSharedPtr<SBox> BriefPhotoHost;
        TSharedPtr<SVerticalBox> BriefMedalsBox;
        TSharedPtr<SVerticalBox> MapGridBox;
        TSharedPtr<SBox> MapPreviewPhotoHost;
        TSharedPtr<SBox> EndlessPreviewPhotoHost;
        TSharedPtr<SScrollBox> GarageScrollBox;
        TSharedPtr<SVerticalBox> GarageCarsBox;
        TSharedPtr<SVerticalBox> GaragePaintsBox;
        TSharedPtr<SVerticalBox> GaragePartsBox;
        TSharedPtr<SVerticalBox> GarageSetupGroupsBox;
        TSharedPtr<SVerticalBox> GarageSetupFieldsBox;
        TSharedPtr<SVerticalBox> GarageSpecsBox;
        TSharedPtr<SBox> HomeMiniCarHost;
        TSharedPtr<SBox> GarageMiniCarHost;
        TSharedPtr<SVerticalBox> SettingsRowsBox;
        TSharedPtr<SVerticalBox> AiRosterBox;
        TSharedPtr<SVerticalBox> AiChallengesBox;
        TSharedPtr<SBox> AiHeroPhotoHost;
        TSharedPtr<SEditableTextBox> AiRenameBox;
        bool bAiRenaming = false;
        bool bAiExpertLabMode = false;
        FString SelectedAiChallengeId = TEXT("ch_first_curve");
        FString AiGpScenarioId = TEXT("coast-club");
        FString CachedAiRosterKey;
        FString CachedAiChallengesKey;
        FString CachedAiHeroPhotoId;
        int32 AiStudioTab = 0;
        int32 AiChartMetric = 0;
        FString AiScenarioId = TEXT("expressway-amber");
        FString AiSurfaceId = TEXT("dry");
        int32 AiTrainingSeconds = 60;
        int32 AiTrainingTraffic = 6;
        int32 AiTrainingRate = 1;
        int32 AiTrainingExplore = 1;
        FString AiAlgo = TEXT("ppo");
        int32 AiHiddenDim = 96;
        FString AiInitMode = TEXT("continue");
        bool bAiCurriculum = false;
        bool bAiUseDemos = false;
        FString AiRewardPreset = TEXT("balanced");
        float AiRewardWeights[5] = { 1.0f, 1.0f, 1.0f, 1.0f, 1.0f };
        bool bAiPrefsHydrated = false;
        FString CachedSyncedDriverId;
        bool bWasOnAiTrainingScreen = false;

        const FAiChallengeItem* FindSelectedAiChallenge() const
        {
            if (!GM.IsValid() || GM->AiChallenges.Num() == 0) return nullptr;
            for (const FAiChallengeItem& Ch : GM->AiChallenges)
            {
                if (Ch.Id == SelectedAiChallengeId) return &Ch;
            }
            return &GM->AiChallenges[0];
        }

        static FString AiStyleDescText(const FString& Preset)
        {
            if (Preset == TEXT("cautious")) return TEXT("提早弯前收油、严守车道中心、拉大跟车安全距");
            if (Preset == TEXT("racer")) return TEXT("拉高巡航极速、强势出弯油门、主打赛道刷圈");
            if (Preset == TEXT("weaver")) return TEXT("遇慢车主动寻缝变道抽头，主打车流高频穿插");
            return TEXT("速度与安全均衡推进，适合综合练车与考级");
        }

        static FString AiChallengeThumbRel(const FString& ChallengeId)
        {
            if (ChallengeId == TEXT("ch_first_curve")) return TEXT("career/first-drive.png");
            if (ChallengeId == TEXT("ch_coast_apex")) return TEXT("maps/coast-club.png");
            if (ChallengeId == TEXT("ch_traffic_weave")) return TEXT("maps/expressway-morning.png");
            if (ChallengeId == TEXT("ch_rain_hazard")) return TEXT("maps/expressway-amber.png");
            if (ChallengeId == TEXT("ch_ridge_hairpin")) return TEXT("maps/ridge-club.png");
            if (ChallengeId == TEXT("ch_loop_duel")) return TEXT("maps/coastal-loop.png");
            return TEXT("maps/coast-club.png");
        }

        static FString AiChallengeShortTag(const FString& ChallengeId)
        {
            if (ChallengeId == TEXT("ch_first_curve")) return TEXT("零基础起步 / 稳过首个海岸弯");
            if (ChallengeId == TEXT("ch_coast_apex")) return TEXT("均速 90+ / 连续 S 弯压线冲刺");
            if (ChallengeId == TEXT("ch_traffic_weave")) return TEXT("12 车流高速 / 连续超车 3 辆");
            if (ChallengeId == TEXT("ch_rain_hazard")) return TEXT("湿滑附着 μ0.68 / 急刹避险");
            if (ChallengeId == TEXT("ch_ridge_hairpin")) return TEXT("山脊双回头弯 / 精准重刹切弯");
            if (ChallengeId == TEXT("ch_loop_duel")) return TEXT("环岛实车对决 / 击败规则大师");
            return TEXT("12 车同屏冲关");
        }

        static FString AiStyleShortName(const FString& Preset)
        {
            if (Preset == TEXT("cautious")) return TEXT("稳健");
            if (Preset == TEXT("racer")) return TEXT("刷圈");
            if (Preset == TEXT("weaver")) return TEXT("穿插");
            return TEXT("均衡");
        }

        FString AiDriverTagsText() const
        {
            if (!GM.IsValid() || GM->AiDriverStyleTags.Num() == 0) return TEXT("潜力新秀");
            FString Joined;
            for (int32 i = 0; i < GM->AiDriverStyleTags.Num(); ++i)
            {
                if (i > 0) Joined += TEXT(" | ");
                Joined += GM->AiDriverStyleTags[i];
            }
            return Joined;
        }

        FString AiGhostOpponentDisplayName() const
        {
            if (!GM.IsValid() || GM->AiGhostOpponent.IsEmpty() || GM->AiGhostOpponent == TEXT("auto"))
            {
                return TEXT("自动（训练前 / 规则基线）");
            }
            if (GM->AiGhostOpponent == TEXT("rule"))
            {
                return TEXT("官方规则基线");
            }
            FString Prefix, OppId;
            if (GM->AiGhostOpponent.Split(TEXT(":"), &Prefix, &OppId))
            {
                for (const FAiDriverItem& D : GM->AiRoster)
                {
                    if (D.DriverId == OppId)
                    {
                        return FString::Printf(TEXT("%s (Gen %d)"), *D.Name, D.Generation);
                    }
                }
            }
            return TEXT("自动（训练前 / 规则基线）");
        }

        static FString EscapeJsonString(const FString& Raw)
        {
            FString Out = Raw;
            Out.ReplaceInline(TEXT("\\"), TEXT("\\\\"));
            Out.ReplaceInline(TEXT("\""), TEXT("\\\""));
            Out.ReplaceInline(TEXT("\n"), TEXT(" "));
            Out.ReplaceInline(TEXT("\r"), TEXT(" "));
            return Out;
        }

        void PushAiStudioPrefsToHost() const
        {
            if (!GM.IsValid() || !GM->bBridgeConnected || !bAiPrefsHydrated
                || CachedSyncedDriverId != GM->AiTrainingDriverId) return;
            const FString Json = FString::Printf(
                TEXT("{\"op\":\"save_ai_prefs\",\"duration\":%d,\"traffic\":%d,\"rate\":%d,\"explore\":%d,\"hidden_dim\":%d,\"scenario_id\":\"%s\",\"surface_id\":\"%s\",\"algo\":\"%s\",\"init_mode\":\"%s\",\"curriculum\":%s,\"use_demos\":%s,\"reward_preset\":\"%s\",\"reward_weights\":{\"speed_weight\":%.3f,\"safety_weight\":%.3f,\"lane_weight\":%.3f,\"smooth_weight\":%.3f,\"overtake_weight\":%.3f}}"),
                AiTrainingSeconds, AiTrainingTraffic, AiTrainingRate, AiTrainingExplore, AiHiddenDim,
                *AiScenarioId, *AiSurfaceId, *AiAlgo, *AiInitMode,
                bAiCurriculum ? TEXT("true") : TEXT("false"),
                bAiUseDemos ? TEXT("true") : TEXT("false"),
                *AiRewardPreset,
                AiRewardWeights[0], AiRewardWeights[1], AiRewardWeights[2], AiRewardWeights[3], AiRewardWeights[4]);
            GM->SendJsonCommand(Json);
        }

        FString AiInitModeHint() const
        {
            if (AiInitMode == TEXT("scratch"))
                return TEXT("从零学起：空白萌新 AI 从 100m 撞墙起步，30 秒内肉眼可见学会控车提速。");
            if (AiInitMode == TEXT("pretrained"))
                return TEXT("重置出厂：回到出厂「海岸一号」96 维公路预训练基线重新开练。");
            return TEXT("继续培养：在当前车手已有车技上继续强化（推荐，完整保留预训练实力）。");
        }

        static FString AiScenarioShortName(const FString& Id)
        {
            if (Id == TEXT("expressway-morning")) return TEXT("晴晨高速");
            if (Id == TEXT("coast-club")) return TEXT("沿海 S 弯");
            if (Id == TEXT("ridge-club")) return TEXT("山脊急弯");
            if (Id == TEXT("coastal-loop")) return TEXT("环岛赛道");
            if (Id == TEXT("adversarial-amber")) return TEXT("突发险情");
            if (Id == TEXT("expressway-amber")) return TEXT("暮金高速");
            return Id;
        }

        static FString AiSurfaceShortName(const FString& Id)
        {
            if (Id == TEXT("wet")) return TEXT("湿滑");
            if (Id == TEXT("storm")) return TEXT("暴雨");
            return TEXT("干爽");
        }

        FString AiLicenseBreakdownText() const
        {
            if (!GM.IsValid() || GM->AiLicenseItems.IsEmpty())
            {
                return TEXT("五维能力雷达由「驾照考评」5 项未见种子盲测生成（干地高速、湿滑高速、湿滑 S 弯、湿滑山脊、突发险情）。");
            }
            FString Out = FString::Printf(TEXT("5 项盲测明细（%s · %.1f 分）："), *GM->AiTrainingLicenseTier, GM->AiTrainingLicenseScore);
            if (!GM->AiLicenseTierNote.IsEmpty())
            {
                Out += FString::Printf(TEXT("\n定级说明：%s"), *GM->AiLicenseTierNote);
            }
            for (const FAiLicenseItem& Row : GM->AiLicenseItems)
            {
                Out += FString::Printf(TEXT("\n%s：%.1f 分 [%s] · %.0fm · 碰撞 %d"),
                    *Row.Label, Row.Score, Row.bPassed ? TEXT("通过") : TEXT("未过"), Row.DistanceM, Row.Collisions);
            }
            return Out;
        }

        FString AiDriverArchiveTooltipText() const
        {
            if (!GM.IsValid()) return FString();
            const FString StepsTxt = GM->AiTrainingTotalSteps >= 1000
                ? FString::Printf(TEXT("%.1fk 步"), GM->AiTrainingTotalSteps / 1000.0f)
                : FString::Printf(TEXT("%d 步"), GM->AiTrainingTotalSteps);
            FString Out = FString::Printf(
                TEXT("车手存档：%s  (Gen %d · %d维 · %s)\n累计训练：%s"),
                *GM->AiTrainingDriverName, GM->AiTrainingGeneration, GM->AiTrainingHiddenDim,
                *GM->AiTrainingAlgo.ToUpper(), *StepsTxt);
            if (!GM->AiScenarioRecords.IsEmpty())
            {
                Out += TEXT("\n\n各赛道已存档最佳：");
                TArray<FString> Keys;
                GM->AiScenarioRecords.GetKeys(Keys);
                Keys.Sort();
                for (const FString& Key : Keys)
                {
                    const FAiScenarioRecord& Rec = GM->AiScenarioRecords[Key];
                    FString ScId = Key;
                    FString SfId = TEXT("dry");
                    Key.Split(TEXT("/"), &ScId, &SfId);
                    Out += FString::Printf(TEXT("\n%s/%s：%.0fm · %.1f km/h · 碰撞 %d"),
                        *AiScenarioShortName(ScId), *AiSurfaceShortName(SfId),
                        Rec.BestDistanceM, FMath::Max(0.0, Rec.BestSpeedKmh), Rec.BestCollisions);
                }
            }
            Out += TEXT("\n\n") + AiLicenseBreakdownText();
            return Out;
        }

        FString AiAlgoHint() const
        {
            if (AiAlgo == TEXT("es"))
                return TEXT("ES 演化：整回合策略突变 + 精英回锚，擅长攻克沿海 S 弯/山脊急弯等硬骨头。");
            return TEXT("PPO 梯度：步级样本效率高，适合高速巡航提速、车流超车与从零入门。");
        }

        bool AiScenarioSupportsTraffic() const
        {
            return AiScenarioId == TEXT("expressway-amber")
                || AiScenarioId == TEXT("expressway-morning")
                || AiScenarioId == TEXT("adversarial-amber");
        }

        FString AiScenarioDesc() const
        {
            FString Base;
            if (AiScenarioId == TEXT("expressway-morning")) Base = TEXT("三车道直道高速：演练高密度车流穿插与高速跟驰。");
            else if (AiScenarioId == TEXT("coast-club")) Base = TEXT("900 米滨海悬崖连续 S 弯：专注弯前制动与流畅重心转移。");
            else if (AiScenarioId == TEXT("ridge-club")) Base = TEXT("1000 米盘山起伏双回头弯：考验下坡重刹与大曲率控车。");
            else if (AiScenarioId == TEXT("coastal-loop")) Base = TEXT("1.35 公里闭合海岛赛道：检验整圈节奏、走线与连续稳态。");
            else if (AiScenarioId == TEXT("adversarial-amber")) Base = TEXT("突发险情高速：注入前车急刹、临道加塞与双闪故障占道。");
            else Base = TEXT("三车道起伏弯坡高速：综合考验高速巡航、弯道控速与变道超车。");
            if (GM.IsValid())
            {
                if (const FAiScenarioRecord* Rec = GM->FindAiScenarioRecord(AiScenarioId, AiSurfaceId))
                {
                    Base += FString::Printf(TEXT("\n当前车手本图存档最佳：%.0fm · 均速 %.1f km/h · 碰撞 %d"),
                        Rec->BestDistanceM, FMath::Max(0.0, Rec->BestSpeedKmh), Rec->BestCollisions);
                }
            }
            return Base;
        }

        void ApplyRewardPreset(const FString& Preset)
        {
            AiRewardPreset = Preset;
            if (Preset == TEXT("cautious"))
            {
                AiRewardWeights[0] = 0.65f; AiRewardWeights[1] = 2.0f; AiRewardWeights[2] = 1.5f; AiRewardWeights[3] = 1.6f; AiRewardWeights[4] = 0.3f;
            }
            else if (Preset == TEXT("racer"))
            {
                AiRewardWeights[0] = 1.8f; AiRewardWeights[1] = 0.8f; AiRewardWeights[2] = 0.15f; AiRewardWeights[3] = 0.4f; AiRewardWeights[4] = 1.2f;
            }
            else if (Preset == TEXT("weaver"))
            {
                AiRewardWeights[0] = 1.5f; AiRewardWeights[1] = 1.2f; AiRewardWeights[2] = 0.4f; AiRewardWeights[3] = 0.6f; AiRewardWeights[4] = 2.0f;
            }
            else
            {
                AiRewardPreset = TEXT("balanced");
                AiRewardWeights[0] = 1.0f; AiRewardWeights[1] = 1.0f; AiRewardWeights[2] = 1.0f; AiRewardWeights[3] = 1.0f; AiRewardWeights[4] = 1.0f;
            }
        }

        TSharedRef<SToolTip> MakeAtelierToolTip(const TCHAR* TipText) const
        {
            return SNew(SToolTip)
                .BorderImage(FCoreStyle::Get().GetBrush("NoBrush"))
                .TextMargin(FMargin(0.0f))
                [
                    SNew(SBorder).BorderImage(WhiteBox())
                    .BorderBackgroundColor(FLinearColor::FromSRGBColor(FColor(74, 92, 114)))
                    .Padding(FMargin(1.0f))
                    [
                        SNew(SBorder).BorderImage(WhiteBox())
                        .BorderBackgroundColor(FLinearColor::FromSRGBColor(FColor(16, 20, 26)))
                        .Padding(FMargin(10.0f, 7.0f))
                        [
                            SNew(STextBlock)
                            .Text(FText::FromString(TipText))
                            .Font(FontRegular(12.5f))
                            .ColorAndOpacity(White)
                            .WrapTextAt(300.0f)
                        ]
                    ]
                ];
        }

        TSharedRef<SToolTip> MakeAtelierToolTipAttr(TAttribute<FText> TipAttr) const
        {
            return SNew(SToolTip)
                .BorderImage(FCoreStyle::Get().GetBrush("NoBrush"))
                .TextMargin(FMargin(0.0f))
                [
                    SNew(SBorder).BorderImage(WhiteBox())
                    .BorderBackgroundColor(FLinearColor::FromSRGBColor(FColor(74, 92, 114)))
                    .Padding(FMargin(1.0f))
                    [
                        SNew(SBorder).BorderImage(WhiteBox())
                        .BorderBackgroundColor(FLinearColor::FromSRGBColor(FColor(16, 20, 26)))
                        .Padding(FMargin(10.0f, 7.0f))
                        [
                            SNew(STextBlock)
                            .Text(TipAttr)
                            .Font(FontRegular(12.5f))
                            .ColorAndOpacity(White)
                            .WrapTextAt(300.0f)
                        ]
                    ]
                ];
        }

        TSharedRef<SWidget> MakeHelpBadge(const TCHAR* TipText) const
        {
            return SNew(SBox).WidthOverride(17.0f).HeightOverride(17.0f)
                .ToolTip(MakeAtelierToolTip(TipText))
                [
                    SNew(SBorder).BorderImage(WhiteBox())
                    .BorderBackgroundColor(FLinearColor::FromSRGBColor(FColor(44, 54, 68)))
                    .HAlign(HAlign_Center).VAlign(VAlign_Center)
                    [
                        SNew(STextBlock).Text(FText::FromString(TEXT("?")))
                        .Font(FontBold(11.0f))
                        .ColorAndOpacity(FLinearColor::FromSRGBColor(FColor(168, 200, 224)))
                    ]
                ];
        }

        TSharedRef<SWidget> MakeHelpBadgeAttr(TAttribute<FText> TipAttr) const
        {
            return SNew(SBox).WidthOverride(17.0f).HeightOverride(17.0f)
                .ToolTip(MakeAtelierToolTipAttr(TipAttr))
                [
                    SNew(SBorder).BorderImage(WhiteBox())
                    .BorderBackgroundColor(FLinearColor::FromSRGBColor(FColor(44, 54, 68)))
                    .HAlign(HAlign_Center).VAlign(VAlign_Center)
                    [
                        SNew(STextBlock).Text(FText::FromString(TEXT("?")))
                        .Font(FontBold(11.0f))
                        .ColorAndOpacity(FLinearColor::FromSRGBColor(FColor(168, 200, 224)))
                    ]
                ];
        }

        TSharedRef<SWidget> SectionLabel(const TCHAR* Label, const TCHAR* TipText = nullptr) const
        {
            TSharedRef<SHorizontalBox> Row = SNew(SHorizontalBox)
                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                [ SNew(STextBlock).Text(FText::FromString(Label)).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ];
            if (TipText && *TipText)
            {
                Row->AddSlot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 0.0f, 0.0f)
                [ MakeHelpBadge(TipText) ];
            }
            return Row;
        }

        TSharedRef<SWidget> SectionLabelDyn(const TCHAR* Label, TAttribute<FText> TipAttr) const
        {
            return SNew(SHorizontalBox)
                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                [ SNew(STextBlock).Text(FText::FromString(Label)).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 0.0f, 0.0f)
                [ MakeHelpBadgeAttr(TipAttr) ];
        }

        TSharedRef<SWidget> TrainingOptions(const TCHAR* Label, int32& Setting,
            const TCHAR* A, int32 AV, const TCHAR* B, int32 BV, const TCHAR* C, int32 CV,
            const TCHAR* HelpTip = nullptr)
        {
            const auto Choice = [this, &Setting](const TCHAR* Name, int32 Value)
            {
                return SNew(SButton)
                    .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                    .ContentPadding(FMargin(0.0f))
                    .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                    .OnClicked_Lambda([this, &Setting, Value]() { Setting = Value; PushAiStudioPrefsToHost(); return FReply::Handled(); })
                    [
                        SNew(SBorder)
                        .BorderImage_Lambda([&Setting, Value]()
                        { return Setting == Value ? &Surfaces().Primary : &Surfaces().Ghost; })
                        .HAlign(HAlign_Center).VAlign(VAlign_Center)
                        .Padding(FMargin(4.0f, 7.0f))
                        [
                            SNew(STextBlock).Text(FText::FromString(Name)).Font(FontBold(13.0f))
                            .ColorAndOpacity_Lambda([&Setting, Value]() -> FSlateColor { return Setting == Value ? Ink : White; })
                        ]
                    ];
            };
            return SNew(SVerticalBox)
                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 5.0f)
                [ SectionLabel(Label, HelpTip) ]
                + SVerticalBox::Slot().AutoHeight()
                [
                    SNew(SHorizontalBox)
                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ Choice(A, AV) ]
                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ Choice(B, BV) ]
                    + SHorizontalBox::Slot().FillWidth(1.0f)[ Choice(C, CV) ]
                ];
        }

        TSharedRef<SWidget> MakeStrChoiceBtn(const TCHAR* Name, FString& Target, const TCHAR* Value, TFunction<void()> Extra = nullptr)
        {
            const FString ValStr(Value);
            return SNew(SButton)
                .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                .ContentPadding(FMargin(0.0f))
                .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                .OnClicked_Lambda([this, &Target, ValStr, Extra]()
                {
                    Target = ValStr;
                    if (Extra) Extra();
                    PushAiStudioPrefsToHost();
                    return FReply::Handled();
                })
                [
                    SNew(SBorder)
                    .BorderImage_Lambda([&Target, ValStr]()
                    { return Target == ValStr ? &Surfaces().Primary : &Surfaces().Ghost; })
                    .HAlign(HAlign_Center).VAlign(VAlign_Center)
                    .Padding(FMargin(4.0f, 7.0f))
                    [
                        SNew(STextBlock).Text(FText::FromString(Name)).Font(FontBold(13.0f))
                        .ColorAndOpacity_Lambda([&Target, ValStr]() -> FSlateColor { return Target == ValStr ? Ink : White; })
                    ]
                ];
        }

        TSharedRef<SWidget> MakeRewardSliderRow(const TCHAR* Label, int32 Idx, float MinV, float MaxV)
        {
            return SNew(SHorizontalBox)
                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.0f, 0.0f, 8.0f, 0.0f)
                [
                    SNew(SBox).WidthOverride(42.0f)
                    [ SNew(STextBlock).Text(FText::FromString(Label)).Font(FontRegular(13.5f)).ColorAndOpacity(White) ]
                ]
                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.0f, 0.0f, 4.0f, 0.0f)
                [
                    SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                    .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                    .OnClicked_Lambda([this, Idx, MinV]()
                    {
                        AiRewardWeights[Idx] = FMath::Max(MinV, FMath::RoundToFloat((AiRewardWeights[Idx] - 0.15f) * 20.0f) / 20.0f);
                        AiRewardPreset = TEXT("custom");
                        PushAiStudioPrefsToHost();
                        return FReply::Handled();
                    })
                    [
                        SNew(SBox).WidthOverride(26.0f).HeightOverride(24.0f)
                        [
                            SNew(SBorder).BorderImage(&Surfaces().Ghost).HAlign(HAlign_Center).VAlign(VAlign_Center)
                            [ SNew(STextBlock).Text(FText::FromString(TEXT("-"))).Font(FontBold(15.0f)).ColorAndOpacity(White) ]
                        ]
                    ]
                ]
                + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center).Padding(4.0f, 0.0f)
                [
                    SNew(SBox).HeightOverride(8.0f)
                    [
                        SNew(SProgressBar).Style(&AtelierBarStyle()).FillColorAndOpacity(Amber)
                        .Percent_Lambda([this, Idx, MinV, MaxV]() -> TOptional<float>
                        {
                            return FMath::Clamp((AiRewardWeights[Idx] - MinV) / FMath::Max(0.1f, MaxV - MinV), 0.0f, 1.0f);
                        })
                    ]
                ]
                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(4.0f, 0.0f, 6.0f, 0.0f)
                [
                    SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                    .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                    .OnClicked_Lambda([this, Idx, MaxV]()
                    {
                        AiRewardWeights[Idx] = FMath::Min(MaxV, FMath::RoundToFloat((AiRewardWeights[Idx] + 0.15f) * 20.0f) / 20.0f);
                        AiRewardPreset = TEXT("custom");
                        PushAiStudioPrefsToHost();
                        return FReply::Handled();
                    })
                    [
                        SNew(SBox).WidthOverride(26.0f).HeightOverride(24.0f)
                        [
                            SNew(SBorder).BorderImage(&Surfaces().Ghost).HAlign(HAlign_Center).VAlign(VAlign_Center)
                            [ SNew(STextBlock).Text(FText::FromString(TEXT("+"))).Font(FontBold(15.0f)).ColorAndOpacity(White) ]
                        ]
                    ]
                ]
                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                [
                    SNew(SBox).WidthOverride(56.0f).HAlign(HAlign_Right)
                    [
                        SNew(STextBlock).Font(FontBold(13.0f)).ColorAndOpacity(Amber)
                        .Text_Lambda([this, Idx]() { return FText::FromString(FString::Printf(TEXT("%.2fx"), AiRewardWeights[Idx])); })
                    ]
                ];
        }

        FText TrainingStatusText() const
        {
            if (!GM.IsValid()) return FText::GetEmpty();
            const FString& Status = GM->AiTrainingStatus;
            if (Status == TEXT("error")) return FText::FromString(TEXT("训练失败"));
            if (GM->AiTrainingDuration <= 0 || Status == TEXT("idle")) return FText::FromString(TEXT("准备训练"));
            FString Prefix = Status == TEXT("running") ? TEXT("训练中")
                : Status == TEXT("stopping") ? TEXT("正在停止")
                : Status == TEXT("stopped") ? TEXT("已停止") : TEXT("训练结束");
            if (Status == TEXT("running") && !GM->AiTrainingPhaseLabel.IsEmpty() && GM->AiTrainingPhaseLabel != TEXT("就绪"))
            {
                Prefix += FString::Printf(TEXT(" · %s"), *GM->AiTrainingPhaseLabel);
            }
            const int32 S = GM->AiTrainingElapsed;
            const int32 D = GM->AiTrainingDuration;
            return FText::FromString(FString::Printf(TEXT("%s  %02d:%02d / %02d:%02d"), *Prefix, S / 60, S % 60, D / 60, D % 60));
        }

        TSharedRef<SWidget> BuildAiTrainingScreen()
        {
            const auto Rule = []()
            {
                return SNew(SBox).HeightOverride(1.0f)
                    [ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge) ];
            };
            const auto Axis = [this](float Alpha)
            {
                return SNew(STextBlock).Text_Lambda([this, Alpha]()
                {
                    const FVector2f Range = TrainingChartRange(GM.Get(), AiChartMetric);
                    const float V = FMath::Lerp(Range.X, Range.Y, Alpha);
                    if (AiChartMetric == 1) return FText::FromString(FString::Printf(TEXT("%.0f km/h"), V));
                    if (AiChartMetric == 2) return FText::FromString(FString::Printf(TEXT("%.0f%%"), V));
                    if (AiChartMetric == 3) return FText::FromString(FString::Printf(TEXT("%.0f"), V));
                    return FText::FromString(FString::Printf(TEXT("%.0fm"), V));
                }).Font(FontBold(11.5f)).ColorAndOpacity(DarkSub);
            };
            const auto StudioTabBtn = [this](const TCHAR* Label, int32 Idx)
            {
                return SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                    .OnClicked_Lambda([this, Idx]() { AiStudioTab = Idx; return FReply::Handled(); })
                    [
                        SNew(SBorder)
                        .BorderImage_Lambda([this, Idx]() { return AiStudioTab == Idx ? &Surfaces().Primary : &Surfaces().Ghost; })
                        .HAlign(HAlign_Center).VAlign(VAlign_Center).Padding(FMargin(6.0f, 8.0f))
                        [
                            SNew(STextBlock).Text(FText::FromString(Label)).Font(FontBold(13.5f))
                            .ColorAndOpacity_Lambda([this, Idx]() -> FSlateColor { return AiStudioTab == Idx ? Ink : White; })
                        ]
                    ];
            };
            const auto MetricTabBtn = [this](const TCHAR* Label, int32 Idx)
            {
                return SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                    .OnClicked_Lambda([this, Idx]() { AiChartMetric = Idx; return FReply::Handled(); })
                    [
                        SNew(SBorder)
                        .BorderImage_Lambda([this, Idx]() { return AiChartMetric == Idx ? &Surfaces().Primary : &Surfaces().Ghost; })
                        .HAlign(HAlign_Center).VAlign(VAlign_Center).Padding(FMargin(10.0f, 4.0f))
                        [
                            SNew(STextBlock).Text(FText::FromString(Label)).Font(FontBold(12.5f))
                            .ColorAndOpacity_Lambda([this, Idx]() -> FSlateColor { return AiChartMetric == Idx ? Ink : Soft; })
                        ]
                    ];
            };
            const auto TrafficBtn = [this](const TCHAR* Name, int32 Val)
            {
                return SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                    .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy() && AiScenarioSupportsTraffic(); })
                    .OnClicked_Lambda([this, Val]() { AiTrainingTraffic = Val; PushAiStudioPrefsToHost(); return FReply::Handled(); })
                    [
                        SNew(SBorder)
                        .BorderImage_Lambda([this, Val]()
                        {
                            const int32 Eff = AiScenarioSupportsTraffic() ? AiTrainingTraffic : 0;
                            return Eff == Val ? &Surfaces().Primary : &Surfaces().Ghost;
                        })
                        .HAlign(HAlign_Center).VAlign(VAlign_Center).Padding(FMargin(4.0f, 7.0f))
                        [
                            SNew(STextBlock).Text(FText::FromString(Name)).Font(FontBold(13.0f))
                            .ColorAndOpacity_Lambda([this, Val]() -> FSlateColor
                            {
                                const int32 Eff = AiScenarioSupportsTraffic() ? AiTrainingTraffic : 0;
                                return Eff == Val ? Ink : (AiScenarioSupportsTraffic() ? White : DarkLocked);
                            })
                        ]
                    ];
            };
            const auto RadarChip = [this](const TCHAR* Label, int32 Idx)
            {
                return SNew(SVerticalBox)
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        SNew(SHorizontalBox)
                        + SHorizontalBox::Slot().FillWidth(1.0f)
                        [ SNew(STextBlock).Text(FText::FromString(Label)).Font(FontRegular(11.5f)).ColorAndOpacity(DarkSub) ]
                        + SHorizontalBox::Slot().AutoWidth()
                        [
                            SNew(STextBlock).Font(FontBold(11.5f)).ColorAndOpacity(White)
                            .Text_Lambda([this, Idx]() { return FText::FromString(FString::Printf(TEXT("%d"), GM.IsValid() ? GM->AiRadar[Idx] : 0)); })
                        ]
                    ]
                    + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 2.0f, 0.0f, 0.0f)
                    [
                        SNew(SBox).HeightOverride(4.5f)
                        [
                            SNew(SProgressBar).Style(&AtelierBarStyle())
                            .FillColorAndOpacity(FLinearColor::FromSRGBColor(FColor(88, 222, 209)))
                            .Percent_Lambda([this, Idx]() -> TOptional<float>
                            { return GM.IsValid() ? FMath::Clamp(GM->AiRadar[Idx] / 100.0f, 0.0f, 1.0f) : 0.0f; })
                        ]
                    ];
            };

            // 学院风格图标磁贴与竞技舞台图文卡构造器
            const auto MakeStyleTile = [this](const TCHAR* Name, const TCHAR* Sub, const TCHAR* IconRel, const TCHAR* PresetVal) -> TSharedRef<SWidget>
            {
                const FString ValStr(PresetVal);
                return SNew(SButton)
                    .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                    .IsFocusable(false)
                    .ContentPadding(FMargin(0.0f))
                    .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                    .OnClicked_Lambda([this, ValStr]()
                    {
                        AiRewardPreset = ValStr;
                        ApplyRewardPreset(ValStr);
                        PushAiStudioPrefsToHost();
                        if (GM.IsValid()) GM->SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                        return FReply::Handled();
                    })
                    [
                        SNew(SBox).HeightOverride(72.0f)
                        [
                            SNew(SBorder)
                            .BorderImage_Lambda([this, ValStr]() -> const FSlateBrush*
                            {
                                return AiRewardPreset == ValStr ? &Surfaces().CardActive : &Surfaces().CardIdle;
                            })
                            .Padding(FMargin(12.0f, 8.0f))
                            .VAlign(VAlign_Center)
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 10.0f, 0.0f))
                                [
                                    SNew(SBox).WidthOverride(24.0f).HeightOverride(24.0f)
                                    [
                                        SNew(SImage)
                                        .Image(BrushOrWhite(IconRel))
                                        .ColorAndOpacity_Lambda([this, ValStr]() -> FSlateColor
                                        {
                                            return AiRewardPreset == ValStr ? Amber : Soft;
                                        })
                                    ]
                                ]
                                + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                [
                                    SNew(SVerticalBox)
                                    + SVerticalBox::Slot().AutoHeight()
                                    [
                                        SNew(STextBlock)
                                        .Text(FText::FromString(Name))
                                        .Font(FontBold(15.5f))
                                        .ColorAndOpacity_Lambda([this, ValStr]() -> FSlateColor
                                        {
                                            return AiRewardPreset == ValStr ? Amber : White;
                                        })
                                    ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 2.0f, 0.0f, 0.0f))
                                    [
                                        SNew(STextBlock)
                                        .Text(FText::FromString(Sub))
                                        .Font(FontRegular(12.0f))
                                        .ColorAndOpacity(DarkSub)
                                    ]
                                ]
                            ]
                        ]
                    ];
            };

            const auto MakeArenaTrackPill = [this](const TCHAR* Name, const TCHAR* ScenId) -> TSharedRef<SWidget>
            {
                const FString IdStr(ScenId);
                return SNew(SButton)
                    .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                    .IsFocusable(false)
                    .ContentPadding(FMargin(0.0f))
                    .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                    .OnClicked_Lambda([this, IdStr]()
                    {
                        AiGpScenarioId = IdStr;
                        if (GM.IsValid()) GM->SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                        return FReply::Handled();
                    })
                    [
                        SNew(SBorder)
                        .BorderImage_Lambda([this, IdStr]() -> const FSlateBrush*
                        {
                            return AiGpScenarioId == IdStr ? &Surfaces().Primary : &Surfaces().Ghost;
                        })
                        .Padding(FMargin(10.0f, 4.0f))
                        [
                            SNew(STextBlock)
                            .Text(FText::FromString(Name))
                            .Font(FontBold(12.0f))
                            .ColorAndOpacity_Lambda([this, IdStr]() -> FSlateColor
                            {
                                return AiGpScenarioId == IdStr ? Ink : Soft;
                            })
                        ]
                    ];
            };

            const auto MakeArenaStageCard = [this](
                const TCHAR* Title,
                const TCHAR* SubTag,
                const TCHAR* ThumbRel,
                FLinearColor TagColor,
                TFunction<void()> OnLaunch) -> TSharedRef<SWidget>
            {
                const FSlateBrush* ThumbB = BrushOrWhite(ThumbRel);
                TSharedPtr<SButton> Btn;
                SAssignNew(Btn, SButton)
                    .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                    .IsFocusable(false)
                    .ContentPadding(FMargin(0.0f))
                    .IsEnabled_Lambda([this]() { return GM.IsValid() && GM->bBridgeConnected && !GM->IsAiTrainingBusy(); })
                    .OnClicked_Lambda([OnLaunch]() { OnLaunch(); return FReply::Handled(); });
                TWeakPtr<SButton> WeakBtn = Btn;
                Btn->SetContent(
                    SNew(SBox).HeightOverride(88.0f)
                    [
                        SNew(SBorder)
                        .BorderImage_Lambda([WeakBtn]() -> const FSlateBrush*
                        {
                            const bool bHov = WeakBtn.IsValid() && WeakBtn.Pin()->IsHovered();
                            return bHov ? &Surfaces().CardActive : &Surfaces().CardIdle;
                        })
                        .Padding(FMargin(9.0f, 8.0f, 14.0f, 8.0f))
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 12.0f, 0.0f))
                            [
                                SNew(SBox).WidthOverride(118.0f).HeightOverride(70.0f).Clipping(EWidgetClipping::ClipToBounds)
                                [
                                    SNew(SScaleBox).Stretch(EStretch::ScaleToFill)
                                    [ SNew(SImage).Image(ThumbB).ColorAndOpacity(White) ]
                                ]
                            ]
                            + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                            [
                                SNew(SVerticalBox)
                                + SVerticalBox::Slot().AutoHeight()
                                [
                                    SNew(STextBlock)
                                    .Text(FText::FromString(Title))
                                    .Font(FontBold(16.0f))
                                    .ColorAndOpacity(White)
                                ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                [
                                    SNew(STextBlock)
                                    .Text(FText::FromString(SubTag))
                                    .Font(FontBold(12.5f))
                                    .ColorAndOpacity(TagColor)
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [
                                SNew(STextBlock)
                                .Text(FText::FromString(TEXT("›")))
                                .Font(FontBold(22.0f))
                                .ColorAndOpacity(Amber)
                            ]
                        ]
                    ]
                );
                return Btn.ToSharedRef();
            };

            const auto MakeKpiTile = [](const TAttribute<FText>& LabelAttr, const TAttribute<FText>& ValAttr, FLinearColor ValColor) -> TSharedRef<SWidget>
            {
                return SNew(SBorder)
                    .BorderImage(WhiteBox())
                    .BorderBackgroundColor(CarbonCard)
                    .Padding(FMargin(14.0f, 10.0f))
                    [
                        SNew(SVerticalBox)
                        + SVerticalBox::Slot().AutoHeight()
                        [
                            SNew(STextBlock)
                            .Text(LabelAttr)
                            .Font(FontRegular(12.0f))
                            .ColorAndOpacity(DarkSub)
                        ]
                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                        [
                            SNew(STextBlock)
                            .Text(ValAttr)
                            .Font(FontDisplay(21.0f))
                            .ColorAndOpacity(ValColor)
                        ]
                    ];
            };

            // 6 格视觉化课题通关进度条
            TSharedRef<SHorizontalBox> MasterySegBar = SNew(SHorizontalBox);
            for (int32 SegIdx = 0; SegIdx < 6; ++SegIdx)
            {
                MasterySegBar->AddSlot().FillWidth(1.0f).Padding(FMargin(0.0f, 0.0f, SegIdx < 5 ? 5.0f : 0.0f, 0.0f))
                [
                    SNew(SBox).HeightOverride(7.0f)
                    [
                        SNew(SBorder)
                        .BorderImage(WhiteBox())
                        .BorderBackgroundColor_Lambda([this, SegIdx]() -> FSlateColor
                        {
                            if (!GM.IsValid() || SegIdx >= GM->AiChallenges.Num()) return CarbonEdge;
                            const FAiChallengeItem& Item = GM->AiChallenges[SegIdx];
                            if (Item.bCleared) return Pine;
                            if (Item.Id == SelectedAiChallengeId) return Amber;
                            return CarbonEdge;
                        })
                    ]
                ];
            }

            return SNew(SBorder)
                .Visibility_Lambda([this]()
                {
                    return GM.IsValid() && GM->RacePhaseCode == 0 && GM->CurrentScreen == EAtelierScreen::AiTraining
                        ? EVisibility::Visible : EVisibility::Collapsed;
                })
                .BorderImage(WhiteBox())
                .BorderBackgroundColor(Backdrop)
                .Padding(FMargin(0.0f))
                [
                    SNew(SVerticalBox)
                    // 顶栏：与无限高速/地图选择页 100% 统一的 Coastal Atelier 顶栏
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        MakeSubPageTopBar(TEXT("AI 车手学院"),
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 12.0f, 0.0f))
                            [
                                SNew(SBox)
                                .ToolTip(MakeAtelierToolTipAttr(TAttribute<FText>::CreateLambda([this]()
                                { return FText::FromString(AiDriverArchiveTooltipText()); })))
                                [
                                    MakePillBadge(
                                        TAttribute<FText>::CreateLambda([this]()
                                        {
                                            if (!GM.IsValid()) return FText::FromString(TEXT("车手 / Gen 0"));
                                            return FText::FromString(FString::Printf(
                                                TEXT("%s  /  Gen %d  /  %s"),
                                                *GM->AiTrainingDriverName, GM->AiTrainingGeneration, *GM->ActiveCarName));
                                        }),
                                        Obsidian, Amber, 13.0f)
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [
                                SNew(SBox).WidthOverride(156.0f)
                                [
                                    MakeAtelierButton(
                                        TAttribute<FText>::CreateLambda([this]()
                                        {
                                            return FText::FromString(bAiExpertLabMode ? TEXT("返回学院") : TEXT("实验室参数"));
                                        }),
                                        false,
                                        [this]()
                                        {
                                            bAiExpertLabMode = !bAiExpertLabMode;
                                            if (GM.IsValid()) GM->SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                                            return FReply::Handled();
                                        },
                                        TEXT("atelier/icon-flask.png"),
                                        40.0f)
                                ]
                            ])
                    ]
                    // 主体内容区：全幅双栏沉浸画廊（视图 0：玩家学院 / 视图 1：实验室参数）
                    + SVerticalBox::Slot().FillHeight(1.0f).Padding(FMargin(32.0f, 16.0f, 32.0f, 14.0f))
                    [
                        SNew(SWidgetSwitcher)
                        .WidgetIndex_Lambda([this]() { return bAiExpertLabMode ? 1 : 0; })
                        // 视图 0：全幅视觉化 AI 车手学院（56% 左栏实景卡片流 + 44% 右栏电影级大图与数值仪表）
                        + SWidgetSwitcher::Slot()
                        [
                            SNew(SHorizontalBox)
                            // 左栏 (56%)：01 闯关课题摄影卡片 + 02 驾驶性格图标块 + 03 竞技舞台缩略图卡
                            + SHorizontalBox::Slot().FillWidth(0.56f).Padding(FMargin(0.0f, 0.0f, 22.0f, 0.0f))
                            [
                                SNew(SVerticalBox)
                                // 01 / 闯关课题
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 8.0f))
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                    [ SNew(STextBlock).Text(FText::FromString(TEXT("01  /  闯关课题"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                    [
                                        MakePillBadge(
                                            TAttribute<FText>::CreateLambda([this]()
                                            {
                                                if (!GM.IsValid()) return FText::FromString(TEXT("0 / 6 已通关"));
                                                return FText::FromString(FString::Printf(TEXT("%d / %d 已通关"), GM->AiChallengeClearedCount, GM->AiChallengeTotalCount));
                                            }),
                                            Obsidian, Pine, 11.5f)
                                    ]
                                ]
                                + SVerticalBox::Slot().FillHeight(1.0f)
                                [
                                    SAssignNew(AiChallengesBox, SVerticalBox)
                                ]
                                // 02 / 驾驶性格
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 10.0f, 0.0f, 8.0f))
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                    [ SNew(STextBlock).Text(FText::FromString(TEXT("02  /  驾驶性格"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                    + SHorizontalBox::Slot().FillWidth(1.0f).HAlign(HAlign_Right).VAlign(VAlign_Center)
                                    [
                                        SNew(STextBlock)
                                        .Text_Lambda([this]() { return FText::FromString(AiStyleDescText(AiRewardPreset)); })
                                        .Font(FontRegular(12.0f)).ColorAndOpacity(Soft)
                                    ]
                                ]
                                + SVerticalBox::Slot().AutoHeight()
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(0.0f, 0.0f, 8.0f, 0.0f))[ MakeStyleTile(TEXT("均衡"), TEXT("综合平衡"), TEXT("atelier/icon-compass.png"), TEXT("balanced")) ]
                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(0.0f, 0.0f, 8.0f, 0.0f))[ MakeStyleTile(TEXT("稳健"), TEXT("安全守道"), TEXT("atelier/icon-shield.png"), TEXT("cautious")) ]
                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(0.0f, 0.0f, 8.0f, 0.0f))[ MakeStyleTile(TEXT("刷圈"), TEXT("极速贴弯"), TEXT("atelier/icon-stopwatch.png"), TEXT("racer")) ]
                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ MakeStyleTile(TEXT("穿插"), TEXT("主动超车"), TEXT("atelier/icon-highway.png"), TEXT("weaver")) ]
                                ]
                                // 03 / 竞技舞台
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 12.0f, 0.0f, 8.0f))
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                    [ SNew(STextBlock).Text(FText::FromString(TEXT("03  /  竞技舞台"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 6.0f, 0.0f))
                                    [ MakeArenaTrackPill(TEXT("沿海 S 弯"), TEXT("coast-club")) ]
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 6.0f, 0.0f))
                                    [ MakeArenaTrackPill(TEXT("暮金高速"), TEXT("expressway-amber")) ]
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                    [ MakeArenaTrackPill(TEXT("碧海环岛"), TEXT("coastal-loop")) ]
                                ]
                                + SVerticalBox::Slot().AutoHeight()
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(0.0f, 0.0f, 10.0f, 0.0f))
                                    [
                                        MakeArenaStageCard(
                                            TEXT("6 车 AI 锦标赛"),
                                            TEXT("多车同场飙车 / 导播观战"),
                                            TEXT("atelier/thumb-career.png"),
                                            Amber,
                                            [this]()
                                            {
                                                if (GM.IsValid())
                                                {
                                                    PushAiStudioPrefsToHost();
                                                    GM->LaunchAiGrandPrix(AiGpScenarioId, AiSurfaceId);
                                                }
                                            })
                                    ]
                                    + SHorizontalBox::Slot().FillWidth(1.0f)
                                    [
                                        MakeArenaStageCard(
                                            TEXT("1v1 宿敌对决"),
                                            TEXT("亲自上阵 / 迎战自训 AI"),
                                            TEXT("atelier/thumb-timetrial.png"),
                                            SteelText,
                                            [this]()
                                            {
                                                if (GM.IsValid())
                                                {
                                                    PushAiStudioPrefsToHost();
                                                    GM->LaunchAiRival1v1(AiGpScenarioId, AiSurfaceId);
                                                }
                                            })
                                    ]
                                ]
                            ]
                            // 右栏 (44%)：电影级实景主视觉 + 三列大数字 KPI + 车手成长卡
                            + SHorizontalBox::Slot().FillWidth(0.44f)
                            [
                                SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge).Padding(FMargin(1.0f))
                                [
                                    SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(ObsidianDeep)
                                    [
                                        SNew(SVerticalBox)
                                        // 上半 54%：全幅 1280x720 实景摄影大图 + 底部暗幕标题
                                        + SVerticalBox::Slot().FillHeight(0.54f)
                                        [
                                            SNew(SOverlay)
                                            + SOverlay::Slot()[ SAssignNew(AiHeroPhotoHost, SBox) ]
                                            // 左上浮动角标：课题序号 + 路面工况
                                            + SOverlay::Slot().HAlign(HAlign_Left).VAlign(VAlign_Top).Padding(FMargin(18.0f, 16.0f))
                                            [
                                                SNew(SHorizontalBox)
                                                + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(0.0f, 0.0f, 8.0f, 0.0f))
                                                [
                                                    MakePillBadge(
                                                        TAttribute<FText>::CreateLambda([this]()
                                                        {
                                                            const FAiChallengeItem* Ch = FindSelectedAiChallenge();
                                                            if (!Ch) return FText::FromString(TEXT("课题 01 / 06"));
                                                            return FText::FromString(Ch->bCleared
                                                                ? FString::Printf(TEXT("课题 %02d / 已通关"), Ch->Order)
                                                                : FString::Printf(TEXT("课题 %02d / 06"), Ch->Order));
                                                        }),
                                                        Amber, Ink, 11.5f)
                                                ]
                                                + SHorizontalBox::Slot().AutoWidth()
                                                [
                                                    MakePillBadge(
                                                        TAttribute<FText>::CreateLambda([this]()
                                                        {
                                                            const FAiChallengeItem* Ch = FindSelectedAiChallenge();
                                                            if (!Ch) return FText::FromString(TEXT("干爽路面"));
                                                            return FText::FromString(FString::Printf(TEXT("%s路面"), *AiSurfaceShortName(Ch->SurfaceId)));
                                                        }),
                                                        SteelBg, SteelText, 11.5f)
                                                ]
                                            ]
                                            // 底部压暗遮罩：大标题 + 赛道/性格推荐标签
                                            + SOverlay::Slot().VAlign(VAlign_Bottom)
                                            [
                                                SNew(SBorder)
                                                .BorderImage(WhiteBox())
                                                .BorderBackgroundColor(FLinearColor(0.007f, 0.010f, 0.018f, 0.86f))
                                                .Padding(FMargin(22.0f, 14.0f))
                                                [
                                                    SNew(SVerticalBox)
                                                    + SVerticalBox::Slot().AutoHeight()
                                                    [
                                                        SNew(STextBlock)
                                                        .Text_Lambda([this]()
                                                        {
                                                            const FAiChallengeItem* Ch = FindSelectedAiChallenge();
                                                            return FText::FromString(Ch ? Ch->Title : TEXT("第一道弯"));
                                                        })
                                                        .Font(FontBold(27.0f)).ColorAndOpacity(White)
                                                    ]
                                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                                    [
                                                        SNew(STextBlock)
                                                        .Text_Lambda([this]()
                                                        {
                                                            const FAiChallengeItem* Ch = FindSelectedAiChallenge();
                                                            if (!Ch) return FText::FromString(TEXT("沿海 S 弯  /  建议性格：均衡"));
                                                            return FText::FromString(FString::Printf(
                                                                TEXT("%s  /  %s  /  推荐：%s"),
                                                                *AiScenarioShortName(Ch->ScenarioId),
                                                                *AiChallengeShortTag(Ch->Id),
                                                                *AiStyleShortName(Ch->RecommendedStyle)));
                                                        })
                                                        .Font(FontBold(13.5f)).ColorAndOpacity(Amber)
                                                    ]
                                                ]
                                            ]
                                        ]
                                        // 下半 46%：三列大号数值 KPI + 6 段进度条 + 车手档案与指纹
                                        + SVerticalBox::Slot().FillHeight(0.46f).Padding(FMargin(20.0f, 16.0f))
                                        [
                                            SNew(SVerticalBox)
                                            // 三列大字指标卡
                                            + SVerticalBox::Slot().AutoHeight()
                                            [
                                                SNew(SHorizontalBox)
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(0.0f, 0.0f, 8.0f, 0.0f))
                                                [
                                                    MakeKpiTile(
                                                        FText::FromString(TEXT("目标里程")),
                                                        TAttribute<FText>::CreateLambda([this]()
                                                        {
                                                            const FAiChallengeItem* Ch = FindSelectedAiChallenge();
                                                            return FText::FromString(FString::Printf(TEXT("%.0f m"), Ch ? Ch->TargetDistanceM : 400.0));
                                                        }),
                                                        Amber)
                                                ]
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(0.0f, 0.0f, 8.0f, 0.0f))
                                                [
                                                    MakeKpiTile(
                                                        FText::FromString(TEXT("通关限时")),
                                                        TAttribute<FText>::CreateLambda([this]()
                                                        {
                                                            const FAiChallengeItem* Ch = FindSelectedAiChallenge();
                                                            return FText::FromString(FString::Printf(TEXT("%.0f s"), Ch ? Ch->MaxSeconds : 16.0));
                                                        }),
                                                        White)
                                                ]
                                                + SHorizontalBox::Slot().FillWidth(1.0f)
                                                [
                                                    MakeKpiTile(
                                                        TAttribute<FText>::CreateLambda([this]()
                                                        {
                                                            const FAiChallengeItem* Ch = FindSelectedAiChallenge();
                                                            if (!Ch) return FText::FromString(TEXT("环境车流"));
                                                            if (Ch->MinSpeedKmh > 0.0) return FText::FromString(TEXT("均速门槛"));
                                                            if (Ch->MinOvertakes > 0) return FText::FromString(TEXT("最少超车"));
                                                            if (Ch->bBeatRule) return FText::FromString(TEXT("核心要求"));
                                                            return FText::FromString(TEXT("社会车流"));
                                                        }),
                                                        TAttribute<FText>::CreateLambda([this]()
                                                        {
                                                            const FAiChallengeItem* Ch = FindSelectedAiChallenge();
                                                            if (!Ch) return FText::FromString(TEXT("无车"));
                                                            if (Ch->MinSpeedKmh > 0.0) return FText::FromString(FString::Printf(TEXT("%.0f km/h"), Ch->MinSpeedKmh));
                                                            if (Ch->MinOvertakes > 0) return FText::FromString(FString::Printf(TEXT("%d 辆"), Ch->MinOvertakes));
                                                            if (Ch->bBeatRule) return FText::FromString(TEXT("击败规则"));
                                                            return FText::FromString(Ch->Traffic > 0 ? FString::Printf(TEXT("%d 辆"), Ch->Traffic) : TEXT("无车"));
                                                        }),
                                                        FLinearColor(0.35f, 0.90f, 0.85f, 1.0f))
                                                ]
                                            ]
                                            // 车手成长卡：名称 + 驾照徽章 + 切换/新分支 + 6 段通关条 + 驾驶指纹
                                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 12.0f, 0.0f, 0.0f))
                                            [
                                                SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonCard).Padding(FMargin(16.0f, 12.0f))
                                                [
                                                    SNew(SVerticalBox)
                                                    + SVerticalBox::Slot().AutoHeight()
                                                    [
                                                        SNew(SHorizontalBox)
                                                        + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 8.0f, 0.0f))
                                                        [
                                                            SNew(STextBlock)
                                                            .OverflowPolicy(ETextOverflowPolicy::Ellipsis)
                                                            .Text_Lambda([this]()
                                                            {
                                                                return FText::FromString(GM.IsValid() ? GM->AiTrainingDriverName : TEXT("海岸一号"));
                                                            })
                                                            .Font(FontBold(16.5f)).ColorAndOpacity(White)
                                                        ]
                                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 8.0f, 0.0f))
                                                        [
                                                            MakePillBadge(
                                                                TAttribute<FText>::CreateLambda([this]()
                                                                {
                                                                    if (!GM.IsValid()) return FText::FromString(TEXT("Gen 0"));
                                                                    return FText::FromString(FString::Printf(TEXT("Gen %d  |  %s"), GM->AiTrainingGeneration, *GM->AiTrainingLicenseTier));
                                                                }),
                                                                Obsidian, Amber, 11.0f)
                                                        ]
                                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 5.0f, 0.0f))
                                                        [
                                                            SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                            .IsEnabled_Lambda([this]() { return GM.IsValid() && GM->AiRoster.Num() > 1 && !GM->IsAiTrainingBusy(); })
                                                            .OnClicked_Lambda([this]()
                                                            {
                                                                if (GM.IsValid() && GM->AiRoster.Num() > 1)
                                                                {
                                                                    int32 Cur = 0;
                                                                    for (int32 i = 0; i < GM->AiRoster.Num(); ++i)
                                                                    {
                                                                        if (GM->AiRoster[i].DriverId == GM->AiTrainingDriverId) { Cur = i; break; }
                                                                    }
                                                                    const int32 Next = (Cur + 1) % GM->AiRoster.Num();
                                                                    GM->SendJsonCommand(FString::Printf(TEXT("{\"op\":\"select_ai_driver\",\"driver_id\":\"%s\"}"), *GM->AiRoster[Next].DriverId));
                                                                }
                                                                return FReply::Handled();
                                                            })
                                                            [
                                                                SNew(SBorder).BorderImage(&Surfaces().Ghost).Padding(FMargin(9.0f, 4.0f))
                                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("切换"))).Font(FontBold(11.5f)).ColorAndOpacity(Soft) ]
                                                            ]
                                                        ]
                                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                                        [
                                                            SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                            .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                            .OnClicked_Lambda([this]()
                                                            {
                                                                if (GM.IsValid()) GM->SendJsonCommand(TEXT("{\"op\":\"clone_ai_driver\"}"));
                                                                return FReply::Handled();
                                                            })
                                                            [
                                                                SNew(SBorder).BorderImage(&Surfaces().Ghost).Padding(FMargin(9.0f, 4.0f))
                                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("新分支"))).Font(FontBold(11.5f)).ColorAndOpacity(Amber) ]
                                                            ]
                                                        ]
                                                    ]
                                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 10.0f, 0.0f, 10.0f))
                                                    [
                                                        SNew(SHorizontalBox)
                                                        + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 10.0f, 0.0f))
                                                        [ MasterySegBar ]
                                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                                        [
                                                            SNew(STextBlock)
                                                            .Text_Lambda([this]()
                                                            {
                                                                if (!GM.IsValid()) return FText::FromString(TEXT("0 / 6"));
                                                                return FText::FromString(FString::Printf(TEXT("%d / %d"), GM->AiChallengeClearedCount, GM->AiChallengeTotalCount));
                                                            })
                                                            .Font(FontDisplay(13.0f)).ColorAndOpacity(Pine)
                                                        ]
                                                    ]
                                                    + SVerticalBox::Slot().AutoHeight()
                                                    [
                                                        SNew(SHorizontalBox)
                                                        + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                                        [
                                                            SNew(STextBlock)
                                                            .OverflowPolicy(ETextOverflowPolicy::Ellipsis)
                                                            .Text_Lambda([this]()
                                                            {
                                                                return FText::FromString(AiDriverTagsText());
                                                            })
                                                            .Font(FontBold(12.5f)).ColorAndOpacity(FLinearColor(0.35f, 0.90f, 0.85f, 1.0f))
                                                        ]
                                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(8.0f, 0.0f, 0.0f, 0.0f))
                                                        [
                                                            SNew(STextBlock)
                                                            .Text_Lambda([this]()
                                                            {
                                                                if (!GM.IsValid()) return FText::GetEmpty();
                                                                return FText::FromString(FString::Printf(TEXT("锦标赛 %d 场 %d 冠"), GM->AiDriverGpRaces, GM->AiDriverGpWins));
                                                            })
                                                            .Font(FontRegular(12.0f)).ColorAndOpacity(DarkSub)
                                                        ]
                                                    ]
                                                ]
                                            ]
                                            + SVerticalBox::Slot().FillHeight(1.0f)[ SNew(SSpacer) ]
                                            // 仅在有真实战报回执时显示单行状态条，静息态零废话
                                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 8.0f, 0.0f, 0.0f))
                                            [
                                                SNew(SBorder).BorderImage(WhiteBox())
                                                .BorderBackgroundColor(FLinearColor(0.14f, 0.12f, 0.06f, 0.92f))
                                                .Padding(FMargin(12.0f, 7.0f))
                                                .Visibility_Lambda([this]()
                                                {
                                                    return (GM.IsValid() && !GM->AiTrainingResult.IsEmpty())
                                                        ? EVisibility::Visible : EVisibility::Collapsed;
                                                })
                                                [
                                                    SNew(STextBlock)
                                                    .OverflowPolicy(ETextOverflowPolicy::Ellipsis)
                                                    .Text_Lambda([this]()
                                                    {
                                                        return FText::FromString(GM.IsValid() ? GM->AiTrainingResult : TEXT(""));
                                                    })
                                                    .Font(FontBold(12.5f)).ColorAndOpacity(Amber)
                                                ]
                                            ]
                                        ]
                                    ]
                                ]
                            ]
                        ]
                        // 视图 1：完整专业实验室参数视图（保留全部 PPO/ES/网络维度/奖励滑块/曲线/驾照/PK/试验台报告）
                        + SWidgetSwitcher::Slot()
                        [
                            SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge).Padding(FMargin(1.0f))
                            [
                                SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(ObsidianDeep).Padding(FMargin(24.0f, 16.0f))
                                [
                                    SNew(SHorizontalBox)
                                    // 左栏 (38%)：三页签精简控制台 + 底部主按钮
                                    + SHorizontalBox::Slot().FillWidth(0.38f).Padding(0.0f, 0.0f, 18.0f, 0.0f)
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 12.0f)
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ StudioTabBtn(TEXT("赛道"), 0) ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ StudioTabBtn(TEXT("性格"), 1) ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f)[ StudioTabBtn(TEXT("进阶"), 2) ]
                                        ]
                                        + SVerticalBox::Slot().FillHeight(1.0f)
                                        [
                                            SNew(SWidgetSwitcher)
                                            .WidgetIndex_Lambda([this]() { return AiStudioTab; })
                                            // Tab 0：赛道与工况
                                            + SWidgetSwitcher::Slot()
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                                                [
                                                    SectionLabelDyn(TEXT("训练赛道"), TAttribute<FText>::CreateLambda([this]()
                                                    { return FText::FromString(AiScenarioDesc()); }))
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 4.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("暮金高速"), AiScenarioId, TEXT("expressway-amber")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("晴晨高速"), AiScenarioId, TEXT("expressway-morning")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ MakeStrChoiceBtn(TEXT("沿海 S 弯"), AiScenarioId, TEXT("coast-club")) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 12.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("山脊急弯"), AiScenarioId, TEXT("ridge-club")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("环岛赛道"), AiScenarioId, TEXT("coastal-loop")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ MakeStrChoiceBtn(TEXT("突发险情"), AiScenarioId, TEXT("adversarial-amber")) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                                                [ SectionLabel(TEXT("路面工况"), TEXT("μ 为轮胎附着系数：干爽 μ1.0 抓地最强；湿滑 μ0.68 附带微侧风；暴雨 μ0.45 附带强侧风且极易推头甩尾。")) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 12.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("干爽 μ1.0"), AiSurfaceId, TEXT("dry")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("湿滑 μ0.68"), AiSurfaceId, TEXT("wet")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ MakeStrChoiceBtn(TEXT("暴雨 μ0.45"), AiSurfaceId, TEXT("storm")) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                                                [ SectionLabel(TEXT("车流密度"), TEXT("仅高速与突发险情赛道支持社会车流；山路与环岛赛道自动为无车专训。")) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 12.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ TrafficBtn(TEXT("无车"), 0) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ TrafficBtn(TEXT("6 辆"), 6) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ TrafficBtn(TEXT("12 辆"), 12) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ TrafficBtn(TEXT("18 辆"), 18) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 12.0f)
                                                [ TrainingOptions(TEXT("训练时长"), AiTrainingSeconds, TEXT("30 秒"), 30, TEXT("1 分钟"), 60, TEXT("3 分钟"), 180) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                                                [
                                                    SectionLabelDyn(TEXT("训练起点"), TAttribute<FText>::CreateLambda([this]()
                                                    { return FText::FromString(AiInitModeHint()); }))
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("继续"), AiInitMode, TEXT("continue")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("从零"), AiInitMode, TEXT("scratch")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ MakeStrChoiceBtn(TEXT("出厂"), AiInitMode, TEXT("pretrained")) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight()
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                        .OnClicked_Lambda([this]() { bAiCurriculum = !bAiCurriculum; PushAiStudioPrefsToHost(); return FReply::Handled(); })
                                                        [
                                                            SNew(SBorder)
                                                            .BorderImage_Lambda([this]() { return bAiCurriculum ? &Surfaces().Primary : &Surfaces().Ghost; })
                                                            .HAlign(HAlign_Center).Padding(FMargin(6.0f, 7.0f))
                                                            [
                                                                SNew(STextBlock).Font(FontBold(13.0f))
                                                                .Text_Lambda([this]() { return FText::FromString(bAiCurriculum ? TEXT("自动科目晋级：开（1–5 科）") : TEXT("自动科目晋级：关")); })
                                                                .ColorAndOpacity_Lambda([this]() -> FSlateColor { return bAiCurriculum ? Ink : White; })
                                                            ]
                                                        ]
                                                    ]
                                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 0.0f, 0.0f)
                                                    [ MakeHelpBadge(TEXT("自动科目晋级：达标后自动从无车直道（科目一）一路晋级至湿滑弯道与突发险情（科目五）；关闭则专注当前所选单图。")) ]
                                                ]
                                            ]
                                            // Tab 1：驾驶性格与示教
                                            + SWidgetSwitcher::Slot()
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                                                [ SectionLabel(TEXT("风格预设"), TEXT("一键切换奖励偏好：均衡（综合）、稳健（重安全平顺）、刷圈（重极速）、穿插（重超车）。")) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 14.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                    [ MakeStrChoiceBtn(TEXT("均衡"), AiRewardPreset, TEXT("balanced"), [this]() { ApplyRewardPreset(TEXT("balanced")); }) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                    [ MakeStrChoiceBtn(TEXT("稳健"), AiRewardPreset, TEXT("cautious"), [this]() { ApplyRewardPreset(TEXT("cautious")); }) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                    [ MakeStrChoiceBtn(TEXT("刷圈"), AiRewardPreset, TEXT("racer"), [this]() { ApplyRewardPreset(TEXT("racer")); }) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)
                                                    [ MakeStrChoiceBtn(TEXT("穿插"), AiRewardPreset, TEXT("weaver"), [this]() { ApplyRewardPreset(TEXT("weaver")); }) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)
                                                [ SectionLabel(TEXT("奖励权重"), TEXT("微调 5 项强化学习奖励系数，直接塑造 AI 的加速、避障、居中、平顺与超车倾向。")) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)[ MakeRewardSliderRow(TEXT("速度"), 0, 0.2f, 2.0f) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)[ MakeRewardSliderRow(TEXT("安全"), 1, 0.2f, 2.5f) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)[ MakeRewardSliderRow(TEXT("车道"), 2, 0.0f, 2.0f) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)[ MakeRewardSliderRow(TEXT("平顺"), 3, 0.0f, 2.0f) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 16.0f)[ MakeRewardSliderRow(TEXT("超车"), 4, 0.0f, 2.0f) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)[ Rule() ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                                    [
                                                        SNew(STextBlock)
                                                        .Text_Lambda([this]()
                                                        {
                                                            const int32 U = GM.IsValid() ? GM->GetUsableDemoCountForScenario(AiScenarioId) : 0;
                                                            const int32 D = GM.IsValid() ? GM->AiTrainingDemoCount : 0;
                                                            const int32 G = GM.IsValid() ? GM->AiTrainingDaggerCount : 0;
                                                            return FText::FromString(FString::Printf(TEXT("本赛道可用 %d 帧（共 %d 示范 / %d 救车）"), U, D, G));
                                                        })
                                                        .Font(FontBold(12.5f)).ColorAndOpacity(White)
                                                    ]
                                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                                    [ MakeHelpBadge(TEXT("示教样本（DAgger / BC）：试跑时按 A/D/S 救车或点「亲自示范」会自动采集帧；点右下角「学习」即可把你的驾驶操作直接教给 AI。")) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                        .OnClicked_Lambda([this]() { bAiUseDemos = !bAiUseDemos; PushAiStudioPrefsToHost(); return FReply::Handled(); })
                                                        [
                                                            SNew(SBorder)
                                                            .BorderImage_Lambda([this]() { return bAiUseDemos ? &Surfaces().Primary : &Surfaces().Ghost; })
                                                            .HAlign(HAlign_Center).Padding(FMargin(6.0f, 7.0f))
                                                            [
                                                                SNew(STextBlock).Font(FontBold(13.0f))
                                                                .Text_Lambda([this]() { return FText::FromString(bAiUseDemos ? TEXT("BC 预热：开") : TEXT("BC 预热：关")); })
                                                                .ColorAndOpacity_Lambda([this]() -> FSlateColor { return bAiUseDemos ? Ink : White; })
                                                            ]
                                                        ]
                                                    ]
                                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 0.0f, 0.0f)
                                                    [ MakeHelpBadge(TEXT("BC（行为克隆）预热：开启后，每次强化学习开始前先用你的示范/救车样本做一轮监督模仿，大幅加快起步收敛。")) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight()
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .ToolTip(MakeAtelierToolTip(TEXT("仅清空当前所选赛道的专属示范与救车样本，完整保留其他赛道录制。")))
                                                        .IsEnabled_Lambda([this]()
                                                        {
                                                            return GM.IsValid() && !GM->IsAiTrainingBusy()
                                                                && (GM->AiTrainingDemoCount + GM->AiTrainingDaggerCount) > 0;
                                                        })
                                                        .OnClicked_Lambda([this]()
                                                        {
                                                            if (GM.IsValid())
                                                            {
                                                                GM->SendJsonCommand(FString::Printf(
                                                                    TEXT("{\"op\":\"clear_ai_demos\",\"scenario_id\":\"%s\"}"),
                                                                    *AiScenarioId));
                                                            }
                                                            return FReply::Handled();
                                                        })
                                                        [
                                                            SNew(SBorder).BorderImage(&Surfaces().Ghost).HAlign(HAlign_Center).Padding(FMargin(6.0f, 6.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("清本图样本"))).Font(FontRegular(12.5f)).ColorAndOpacity(Soft) ]
                                                        ]
                                                    ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .ToolTip(MakeAtelierToolTip(TEXT("清空全部赛道的示范与救车样本（包含旧版未标赛道样本）。")))
                                                        .IsEnabled_Lambda([this]()
                                                        {
                                                            return GM.IsValid() && !GM->IsAiTrainingBusy()
                                                                && (GM->AiTrainingDemoCount + GM->AiTrainingDaggerCount) > 0;
                                                        })
                                                        .OnClicked_Lambda([this]()
                                                        {
                                                            if (GM.IsValid()) GM->SendSimpleCommand(TEXT("clear_ai_demos"));
                                                            return FReply::Handled();
                                                        })
                                                        [
                                                            SNew(SBorder).BorderImage(&Surfaces().Ghost).HAlign(HAlign_Center).Padding(FMargin(6.0f, 6.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("清空全部"))).Font(FontRegular(12.5f)).ColorAndOpacity(DarkSub) ]
                                                        ]
                                                    ]
                                                ]
                                            ]
                                            // Tab 2：进阶算法与车手名册
                                            + SWidgetSwitcher::Slot()
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 5.0f)
                                                [
                                                    SectionLabelDyn(TEXT("算法"), TAttribute<FText>::CreateLambda([this]()
                                                    { return FText::FromString(AiAlgoHint()); }))
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("PPO 梯度"), AiAlgo, TEXT("ppo")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ MakeStrChoiceBtn(TEXT("ES 演化"), AiAlgo, TEXT("es")) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 5.0f)
                                                [ SectionLabel(TEXT("网络规模"), TEXT("策略网络隐藏层宽度：32 轻量最快，64 均衡，96 匹配出厂预训练「海岸一号」，128 表达能力最强。跨维度续训会自动蒸馏继承车技。")) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                        .OnClicked_Lambda([this]() { AiHiddenDim = 32; PushAiStudioPrefsToHost(); return FReply::Handled(); })
                                                        [
                                                            SNew(SBorder).BorderImage_Lambda([this]() { return AiHiddenDim == 32 ? &Surfaces().Primary : &Surfaces().Ghost; })
                                                            .HAlign(HAlign_Center).Padding(FMargin(4.0f, 7.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("32"))).Font(FontBold(13.0f)).ColorAndOpacity_Lambda([this]() -> FSlateColor { return AiHiddenDim == 32 ? Ink : White; }) ]
                                                        ]
                                                    ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                        .OnClicked_Lambda([this]() { AiHiddenDim = 64; PushAiStudioPrefsToHost(); return FReply::Handled(); })
                                                        [
                                                            SNew(SBorder).BorderImage_Lambda([this]() { return AiHiddenDim == 64 ? &Surfaces().Primary : &Surfaces().Ghost; })
                                                            .HAlign(HAlign_Center).Padding(FMargin(4.0f, 7.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("64"))).Font(FontBold(13.0f)).ColorAndOpacity_Lambda([this]() -> FSlateColor { return AiHiddenDim == 64 ? Ink : White; }) ]
                                                        ]
                                                    ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                        .OnClicked_Lambda([this]() { AiHiddenDim = 96; PushAiStudioPrefsToHost(); return FReply::Handled(); })
                                                        [
                                                            SNew(SBorder).BorderImage_Lambda([this]() { return AiHiddenDim == 96 ? &Surfaces().Primary : &Surfaces().Ghost; })
                                                            .HAlign(HAlign_Center).Padding(FMargin(4.0f, 7.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("96"))).Font(FontBold(13.0f)).ColorAndOpacity_Lambda([this]() -> FSlateColor { return AiHiddenDim == 96 ? Ink : White; }) ]
                                                        ]
                                                    ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                        .OnClicked_Lambda([this]() { AiHiddenDim = 128; PushAiStudioPrefsToHost(); return FReply::Handled(); })
                                                        [
                                                            SNew(SBorder).BorderImage_Lambda([this]() { return AiHiddenDim == 128 ? &Surfaces().Primary : &Surfaces().Ghost; })
                                                            .HAlign(HAlign_Center).Padding(FMargin(4.0f, 7.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("128"))).Font(FontBold(13.0f)).ColorAndOpacity_Lambda([this]() -> FSlateColor { return AiHiddenDim == 128 ? Ink : White; }) ]
                                                        ]
                                                    ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 6.0f, 0.0f)
                                                    [ TrainingOptions(TEXT("学习率"), AiTrainingRate, TEXT("低"), 0, TEXT("中"), 1, TEXT("高"), 2, TEXT("单次权重更新步长：偏低稳健精调，偏高见效更快但波动略大。")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)
                                                    [ TrainingOptions(TEXT("探索"), AiTrainingExplore, TEXT("稳"), 0, TEXT("中"), 1, TEXT("狂"), 2, TEXT("动作/策略随机扰动幅度：卡在弯道瓶颈时可调高以跳出局部最优。")) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 2.0f, 0.0f, 6.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                                    [ SNew(STextBlock).Text(FText::FromString(TEXT("车手名册"))).Font(FontBold(13.5f)).ColorAndOpacity(White) ]
                                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 0.0f, 0.0f)
                                                    [ MakeHelpBadge(TEXT("点击任意车手切换继续培养；点「PK」发起 3 种子同场对决并设为试跑幽灵对手；「克隆」复制分支做对照实验。")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ SNew(SSpacer) ]
                                                    + SHorizontalBox::Slot().AutoWidth().Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .ToolTip(MakeAtelierToolTip(TEXT("与官方规则基线进行 3 种子公平 PK，并将规则基线设为试跑对比幽灵。")))
                                                        .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                        .OnClicked_Lambda([this]()
                                                        {
                                                            if (GM.IsValid())
                                                            {
                                                                GM->SendJsonCommand(FString::Printf(
                                                                    TEXT("{\"op\":\"run_ai_pk\",\"opponent\":\"rule\",\"scenario_id\":\"%s\",\"surface_id\":\"%s\",\"traffic\":%d}"),
                                                                    *AiScenarioId, *AiSurfaceId, AiScenarioSupportsTraffic() ? AiTrainingTraffic : 0));
                                                            }
                                                            return FReply::Handled();
                                                        })
                                                        [
                                                            SNew(SBorder).BorderImage(&Surfaces().Ghost).Padding(FMargin(7.0f, 4.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("战规则"))).Font(FontBold(11.5f)).ColorAndOpacity(FLinearColor(0.45f, 0.88f, 0.92f)) ]
                                                        ]
                                                    ]
                                                    + SHorizontalBox::Slot().AutoWidth().Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                        .OnClicked_Lambda([this]() { if (GM.IsValid()) GM->SendSimpleCommand(TEXT("clone_ai_driver")); return FReply::Handled(); })
                                                        [
                                                            SNew(SBorder).BorderImage(&Surfaces().Ghost).Padding(FMargin(7.0f, 4.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("克隆"))).Font(FontBold(11.5f)).ColorAndOpacity(Amber) ]
                                                        ]
                                                    ]
                                                    + SHorizontalBox::Slot().AutoWidth().Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .ToolTip(MakeAtelierToolTip(TEXT("为当前激活车手重命名，便于区分不同路线与风格分支。")))
                                                        .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                        .OnClicked_Lambda([this]()
                                                        {
                                                            bAiRenaming = !bAiRenaming;
                                                            if (bAiRenaming && AiRenameBox.IsValid() && GM.IsValid())
                                                            {
                                                                AiRenameBox->SetText(FText::FromString(GM->AiTrainingDriverName));
                                                            }
                                                            return FReply::Handled();
                                                        })
                                                        [
                                                            SNew(SBorder).BorderImage_Lambda([this]() { return bAiRenaming ? &Surfaces().Primary : &Surfaces().Ghost; }).Padding(FMargin(7.0f, 4.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("改名"))).Font(FontRegular(11.5f)).ColorAndOpacity_Lambda([this]() -> FSlateColor { return bAiRenaming ? Ink : White; }) ]
                                                        ]
                                                    ]
                                                    + SHorizontalBox::Slot().AutoWidth()
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                        .OnClicked_Lambda([this]() { if (GM.IsValid()) GM->SendSimpleCommand(TEXT("export_ai_driver")); return FReply::Handled(); })
                                                        [
                                                            SNew(SBorder).BorderImage(&Surfaces().Ghost).Padding(FMargin(7.0f, 4.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("导出"))).Font(FontRegular(11.5f)).ColorAndOpacity(White) ]
                                                        ]
                                                    ]
                                                ]
                                                // 内联车手改名栏（点「改名」展开）
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    .Visibility_Lambda([this]() { return bAiRenaming ? EVisibility::Visible : EVisibility::Collapsed; })
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                    [
                                                        SAssignNew(AiRenameBox, SEditableTextBox)
                                                        .HintText(FText::FromString(TEXT("输入新车手名…")))
                                                        .Font(FontRegular(12.0f))
                                                    ]
                                                    + SHorizontalBox::Slot().AutoWidth().Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .OnClicked_Lambda([this]()
                                                        {
                                                            if (GM.IsValid() && AiRenameBox.IsValid())
                                                            {
                                                                const FString Trimmed = AiRenameBox->GetText().ToString().TrimStartAndEnd();
                                                                if (!Trimmed.IsEmpty())
                                                                {
                                                                    GM->SendJsonCommand(FString::Printf(
                                                                        TEXT("{\"op\":\"rename_ai_driver\",\"name\":\"%s\"}"),
                                                                        *EscapeJsonString(Trimmed)));
                                                                }
                                                            }
                                                            bAiRenaming = false;
                                                            return FReply::Handled();
                                                        })
                                                        [
                                                            SNew(SBorder).BorderImage(&Surfaces().Primary).Padding(FMargin(8.0f, 4.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("保存"))).Font(FontBold(11.5f)).ColorAndOpacity(Ink) ]
                                                        ]
                                                    ]
                                                    + SHorizontalBox::Slot().AutoWidth()
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .OnClicked_Lambda([this]() { bAiRenaming = false; return FReply::Handled(); })
                                                        [
                                                            SNew(SBorder).BorderImage(&Surfaces().Ghost).Padding(FMargin(7.0f, 4.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("取消"))).Font(FontRegular(11.5f)).ColorAndOpacity(Soft) ]
                                                        ]
                                                    ]
                                                ]
                                                // 当前试跑对比幽灵状态条 + 一键切回自动
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                                                [
                                                    SNew(SBorder).BorderImage(WhiteBox())
                                                    .BorderBackgroundColor(FLinearColor::FromSRGBColor(FColor(27, 33, 41)))
                                                    .Padding(FMargin(8.0f, 4.0f))
                                                    [
                                                        SNew(SHorizontalBox)
                                                        + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                                        [
                                                            SNew(STextBlock)
                                                            .Text_Lambda([this]()
                                                            {
                                                                return FText::FromString(FString::Printf(TEXT("试跑幽灵：%s"), *AiGhostOpponentDisplayName()));
                                                            })
                                                            .Font(FontRegular(11.5f)).ColorAndOpacity(FLinearColor(0.68f, 0.88f, 0.94f))
                                                            .OverflowPolicy(ETextOverflowPolicy::Ellipsis)
                                                        ]
                                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(6.0f, 0.0f, 0.0f, 0.0f)
                                                        [
                                                            SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                            .Visibility_Lambda([this]()
                                                            {
                                                                return (GM.IsValid() && !GM->AiGhostOpponent.IsEmpty() && GM->AiGhostOpponent != TEXT("auto"))
                                                                    ? EVisibility::Visible : EVisibility::Collapsed;
                                                            })
                                                            .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                            .OnClicked_Lambda([this]()
                                                            {
                                                                if (GM.IsValid())
                                                                {
                                                                    GM->SendJsonCommand(TEXT("{\"op\":\"set_ai_ghost_opponent\",\"opponent\":\"auto\"}"));
                                                                }
                                                                return FReply::Handled();
                                                            })
                                                            [
                                                                SNew(SBorder).BorderImage(&Surfaces().Ghost).Padding(FMargin(6.0f, 2.0f))
                                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("切回自动"))).Font(FontRegular(11.0f)).ColorAndOpacity(Soft) ]
                                                            ]
                                                        ]
                                                    ]
                                                ]
                                                + SVerticalBox::Slot().FillHeight(1.0f)
                                                [
                                                    SNew(SScrollBox)
                                                    + SScrollBox::Slot()[ SAssignNew(AiRosterBox, SVerticalBox) ]
                                                ]
                                            ]
                                        ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 10.0f, 0.0f, 0.0f)
                                        [
                                            MakeAtelierButton(TAttribute<FText>::CreateLambda([this]()
                                            {
                                                return FText::FromString(GM.IsValid() && GM->IsAiTrainingBusy() ? TEXT("停止训练") : TEXT("开始训练"));
                                            }), true, [this]()
                                            {
                                                if (!GM.IsValid()) return FReply::Handled();
                                                if (GM->IsAiTrainingBusy())
                                                {
                                                    GM->SendSimpleCommand(TEXT("stop_ai_training"));
                                                }
                                                else
                                                {
                                                    const int32 EffTraffic = AiScenarioSupportsTraffic() ? AiTrainingTraffic : 0;
                                                    const FString Json = FString::Printf(
                                                        TEXT("{\"op\":\"start_ai_training\",\"duration\":%d,\"traffic\":%d,\"rate\":%d,\"explore\":%d,\"hidden_dim\":%d,\"scenario_id\":\"%s\",\"surface_id\":\"%s\",\"algo\":\"%s\",\"init_mode\":\"%s\",\"curriculum\":%s,\"use_demos\":%s,\"reward_preset\":\"%s\",\"reward_weights\":{\"speed_weight\":%.3f,\"safety_weight\":%.3f,\"lane_weight\":%.3f,\"smooth_weight\":%.3f,\"overtake_weight\":%.3f}}"),
                                                        AiTrainingSeconds, EffTraffic, AiTrainingRate, AiTrainingExplore, AiHiddenDim,
                                                        *AiScenarioId, *AiSurfaceId, *AiAlgo, *AiInitMode,
                                                        bAiCurriculum ? TEXT("true") : TEXT("false"),
                                                        bAiUseDemos ? TEXT("true") : TEXT("false"),
                                                        *AiRewardPreset,
                                                        AiRewardWeights[0], AiRewardWeights[1], AiRewardWeights[2], AiRewardWeights[3], AiRewardWeights[4]);
                                                    GM->SendJsonCommand(Json);
                                                }
                                                return FReply::Handled();
                                            }, TEXT(""), 46.0f, TAttribute<bool>::CreateLambda([this]()
                                            { return GM.IsValid() && GM->bBridgeConnected && GM->AiTrainingStatus != TEXT("stopping"); }))
                                        ]
                                    ]
                                    + SHorizontalBox::Slot().AutoWidth()
                                    [
                                        SNew(SBox).WidthOverride(1.0f)
                                        [ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge) ]
                                    ]
                                    // 右栏 (62%)：实时演化曲线、精简归因与五大实战按钮
                                    + SHorizontalBox::Slot().FillWidth(0.62f).Padding(18.0f, 0.0f, 0.0f, 0.0f)
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                            [
                                                SNew(STextBlock).Text_Lambda([this]() { return TrainingStatusText(); })
                                                .Font(FontBold(17.5f)).ColorAndOpacity(White)
                                            ]
                                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                            [
                                                SNew(STextBlock)
                                                .Text_Lambda([this]()
                                                {
                                                    if (!GM.IsValid()) return FText::GetEmpty();
                                                    const FString Stage = GM->AiTrainingCurriculumLabel.IsEmpty()
                                                        ? FString::Printf(TEXT("%s / %s"), *GM->AiTrainingScenarioName, *GM->AiTrainingSurfaceName)
                                                        : GM->AiTrainingCurriculumLabel;
                                                    const FString StepsTxt = GM->AiTrainingTotalSteps >= 1000
                                                        ? FString::Printf(TEXT("%.1fk 步"), GM->AiTrainingTotalSteps / 1000.0f)
                                                        : FString::Printf(TEXT("%d 步"), GM->AiTrainingTotalSteps);
                                                    if (GM->IsAiTrainingBusy())
                                                    {
                                                        return FText::FromString(FString::Printf(
                                                            TEXT("%s  |  %d 步/秒  (%s)"),
                                                            *Stage, GM->AiTrainingStepsPerSec, *StepsTxt));
                                                    }
                                                    return FText::FromString(FString::Printf(
                                                        TEXT("%s  |  累计 %s"), *Stage, *StepsTxt));
                                                })
                                                .Font(FontRegular(13.0f)).ColorAndOpacity(FLinearColor(0.68f, 0.88f, 0.94f))
                                            ]
                                        ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)
                                        [
                                            SNew(SBox).HeightOverride(6.5f)
                                            [
                                                SNew(SProgressBar).Style(&AtelierBarStyle()).FillColorAndOpacity(Amber)
                                                .Percent_Lambda([this]() -> TOptional<float>
                                                {
                                                    return GM.IsValid() && GM->AiTrainingDuration > 0
                                                        ? float(GM->AiTrainingElapsed) / GM->AiTrainingDuration : 0.0f;
                                                })
                                            ]
                                        ]
                                        // 图表指标切换
                                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().AutoWidth().Padding(0.0f, 0.0f, 5.0f, 0.0f)[ MetricTabBtn(TEXT("里程"), 0) ]
                                            + SHorizontalBox::Slot().AutoWidth().Padding(0.0f, 0.0f, 5.0f, 0.0f)[ MetricTabBtn(TEXT("均速"), 1) ]
                                            + SHorizontalBox::Slot().AutoWidth().Padding(0.0f, 0.0f, 5.0f, 0.0f)[ MetricTabBtn(TEXT("零撞率"), 2) ]
                                            + SHorizontalBox::Slot().AutoWidth()[ MetricTabBtn(TEXT("奖励"), 3) ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f).HAlign(HAlign_Right).VAlign(VAlign_Center).Padding(0.0f, 0.0f, 6.0f, 0.0f)
                                            [
                                                SNew(STextBlock)
                                                .Text_Lambda([this]()
                                                {
                                                    if (!GM.IsValid()) return FText::FromString(TEXT("已评估 0 次"));
                                                    if (!GM->AiTrainingPoints.IsEmpty()
                                                        && (GM->AiHistoryScenarioId != AiScenarioId || GM->AiHistorySurfaceId != AiSurfaceId))
                                                    {
                                                        return FText::FromString(FString::Printf(
                                                            TEXT("曲线：%s/%s · 已评估 %d 次"),
                                                            *AiScenarioShortName(GM->AiHistoryScenarioId),
                                                            *AiSurfaceShortName(GM->AiHistorySurfaceId),
                                                            GM->AiTrainingUpdates));
                                                    }
                                                    return FText::FromString(FString::Printf(TEXT("已评估 %d 次"), GM->AiTrainingUpdates));
                                                })
                                                .Font(FontRegular(12.0f)).ColorAndOpacity(DarkSub)
                                            ]
                                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                            [ MakeHelpBadge(TEXT("实线为本轮各次留出评估得分，虚线为本轮起始基线；每有新突破自动保存当前最佳权重。")) ]
                                        ]
                                        + SVerticalBox::Slot().FillHeight(1.0f).Padding(0.0f, 2.0f, 0.0f, 10.0f)
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().AutoWidth().Padding(0.0f, 0.0f, 8.0f, 0.0f)
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right)[ Axis(1.0f) ]
                                                + SVerticalBox::Slot().FillHeight(1.0f).HAlign(HAlign_Right).VAlign(VAlign_Center)[ Axis(0.5f) ]
                                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right)[ Axis(0.0f) ]
                                            ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f)
                                            [
                                                SNew(SAiTrainingChart).GameMode(GM)
                                                .MetricIndex_Lambda([this]() { return AiChartMetric; })
                                            ]
                                        ]
                                        // 精简单行归因条（悬浮问号查看实时诊断建议）
                                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)
                                        [
                                            SNew(SBorder).BorderImage(WhiteBox())
                                            .BorderBackgroundColor(FLinearColor::FromSRGBColor(FColor(28, 34, 42)))
                                            .Padding(FMargin(12.0f, 7.0f))
                                            [
                                                SNew(SHorizontalBox)
                                                + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        if (!GM.IsValid()) return FText::GetEmpty();
                                                        const int32 Total = GM->AiFailCollision + GM->AiFailOffroad + GM->AiFailStalled + GM->AiFailFinished + GM->AiFailTimeLimit;
                                                        FString Base = Total <= 0
                                                            ? TEXT("回合归因：等待采样")
                                                            : FString::Printf(
                                                                TEXT("回合 %d | 撞 %d | 冲出 %d | 停滞 %d | 完赛 %d"),
                                                                Total, GM->AiFailCollision, GM->AiFailOffroad, GM->AiFailStalled,
                                                                GM->AiFailFinished + GM->AiFailTimeLimit);
                                                        if (!GM->AiLastFailureSpot.IsEmpty())
                                                        {
                                                            Base += FString::Printf(TEXT("  ·  最近失误：%s"), *GM->AiLastFailureSpot);
                                                        }
                                                        return FText::FromString(Base);
                                                    })
                                                    .Font(FontBold(12.0f)).ColorAndOpacity(Soft)
                                                ]
                                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(8.0f, 0.0f, 0.0f, 0.0f)
                                                [
                                                    MakeHelpBadgeAttr(TAttribute<FText>::CreateLambda([this]()
                                                    {
                                                        return FText::FromString(GM.IsValid() && !GM->AiTrainingAdvice.IsEmpty()
                                                            ? FString::Printf(TEXT("诊断建议：%s"), *GM->AiTrainingAdvice)
                                                            : TEXT("诊断建议：训练开始后将根据碰撞/冲出/停滞比例给出调参建议。"));
                                                    }))
                                                ]
                                            ]
                                        ]
                                        // 成绩摘要 + 五维能力雷达条
                                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().FillWidth(0.55f).VAlign(VAlign_Center).Padding(0.0f, 0.0f, 12.0f, 0.0f)
                                            [
                                                SNew(SVerticalBox)
                                                .Clipping(EWidgetClipping::ClipToBounds)
                                                + SVerticalBox::Slot().AutoHeight()
                                                [
                                                    SNew(STextBlock).Text_Lambda([this]()
                                                    {
                                                        if (!GM.IsValid() || GM->AiTrainingBestM < 0.0)
                                                            return FText::FromString(TEXT("起始 — › 最佳 — | 碰撞 —"));
                                                        const double Base = GM->AiTrainingBaselineM >= 0.0 ? GM->AiTrainingBaselineM : GM->AiTrainingBestM;
                                                        return FText::FromString(FString::Printf(TEXT("起始 %.0fm › 最佳 %.0fm (%+.0fm) | 碰撞 %d"),
                                                            Base, GM->AiTrainingBestM, GM->AiTrainingBestM - Base, GM->AiTrainingCollisions));
                                                    })
                                                    .Font(FontBold(13.5f))
                                                    .ColorAndOpacity_Lambda([this]() -> FSlateColor
                                                    {
                                                        if (GM.IsValid() && GM->AiTrainingBestM >= 0.0 && GM->AiTrainingBaselineM >= 0.0
                                                            && GM->AiTrainingBestM > GM->AiTrainingBaselineM + 10.0)
                                                        {
                                                            return FLinearColor::FromSRGBColor(FColor(112, 232, 168));
                                                        }
                                                        return White;
                                                    })
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 4.0f, 0.0f, 0.0f)
                                                [
                                                    SNew(STextBlock).Text_Lambda([this]()
                                                    {
                                                        if (!GM.IsValid() || GM->AiTrainingBestSpeedKmh < 0.0)
                                                            return FText::FromString(TEXT("均速 — | 超车 — | 安全 —"));
                                                        return FText::FromString(FString::Printf(TEXT("均速 %.1f km/h | 超车 %d | 安全 %.0f%%"),
                                                            GM->AiTrainingBestSpeedKmh, GM->AiTrainingOvertakes,
                                                            GM->AiTrainingBestSafetyPct >= 0.0 ? GM->AiTrainingBestSafetyPct : 0.0));
                                                    }).Font(FontRegular(12.5f)).ColorAndOpacity(Soft)
                                                ]
                                            ]
                                            + SHorizontalBox::Slot().FillWidth(0.45f).VAlign(VAlign_Center)
                                            [
                                                SNew(SHorizontalBox)
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 5.0f, 0.0f)[ RadarChip(TEXT("速度"), 0) ]
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 5.0f, 0.0f)[ RadarChip(TEXT("安全"), 1) ]
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 5.0f, 0.0f)[ RadarChip(TEXT("平顺"), 2) ]
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 5.0f, 0.0f)[ RadarChip(TEXT("超车"), 3) ]
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 5.0f, 0.0f)[ RadarChip(TEXT("湿滑"), 4) ]
                                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                [
                                                    SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                    .Visibility_Lambda([this]()
                                                    {
                                                        return (GM.IsValid() && GM->bHasAiWeakestExam && GM->AiWeakestExamItem.Score < 85.0)
                                                            ? EVisibility::Visible : EVisibility::Collapsed;
                                                    })
                                                    .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                    .ToolTip(MakeAtelierToolTipAttr(TAttribute<FText>::CreateLambda([this]()
                                                    {
                                                        if (!GM.IsValid() || !GM->bHasAiWeakestExam) return FText::GetEmpty();
                                                        const FAiLicenseItem& W = GM->AiWeakestExamItem;
                                                        return FText::FromString(FString::Printf(
                                                            TEXT("一键补练弱项：%s（%.1f 分）\n自动切换至该赛道、路面与车流密度准备专项训练。"),
                                                            *W.Label, W.Score));
                                                    })))
                                                    .OnClicked_Lambda([this]()
                                                    {
                                                        if (GM.IsValid() && GM->bHasAiWeakestExam)
                                                        {
                                                            const FAiLicenseItem& W = GM->AiWeakestExamItem;
                                                            AiScenarioId = W.ScenarioId;
                                                            AiSurfaceId = W.SurfaceId;
                                                            if (W.Traffic == 0 || W.Traffic == 6 || W.Traffic == 12 || W.Traffic == 18)
                                                                AiTrainingTraffic = W.Traffic;
                                                            AiStudioTab = 0;
                                                            PushAiStudioPrefsToHost();
                                                        }
                                                        return FReply::Handled();
                                                    })
                                                    [
                                                        SNew(SBorder).BorderImage(&Surfaces().Ghost).Padding(FMargin(6.0f, 3.0f))
                                                        [ SNew(STextBlock).Text(FText::FromString(TEXT("补练"))).Font(FontBold(11.0f)).ColorAndOpacity(Amber) ]
                                                    ]
                                                ]
                                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                                [
                                                    MakeHelpBadgeAttr(TAttribute<FText>::CreateLambda([this]()
                                                    { return FText::FromString(AiLicenseBreakdownText()); }))
                                                ]
                                            ]
                                        ]
                                        + SVerticalBox::Slot().AutoHeight()[ Rule() ]
                                        // 反馈与实时教练提示（操作回执优先琥珀高亮，常态展示最新调参建议）
                                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 6.0f, 0.0f, 6.0f)
                                        [
                                            SNew(SBorder).BorderImage(WhiteBox())
                                            .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                                            {
                                                if (GM.IsValid() && !GM->AiTrainingResult.IsEmpty())
                                                    return FLinearColor::FromSRGBColor(FColor(34, 32, 24));
                                                return FLinearColor::FromSRGBColor(FColor(24, 31, 38));
                                            })
                                            .Padding(FMargin(10.0f, 6.0f))
                                            .Visibility_Lambda([this]()
                                            {
                                                return GM.IsValid() && (!GM->AiTrainingResult.IsEmpty() || !GM->AiTrainingAdvice.IsEmpty())
                                                    ? EVisibility::Visible : EVisibility::Collapsed;
                                            })
                                            [
                                                SNew(STextBlock)
                                                .AutoWrapText(true)
                                                .Text_Lambda([this]()
                                                {
                                                    if (!GM.IsValid()) return FText::GetEmpty();
                                                    if (!GM->AiTrainingResult.IsEmpty()) return FText::FromString(GM->AiTrainingResult);
                                                    return FText::FromString(FString::Printf(TEXT("教练建议：%s"), *GM->AiTrainingAdvice));
                                                })
                                                .Font(FontRegular(12.5f))
                                                .ColorAndOpacity_Lambda([this]() -> FSlateColor
                                                {
                                                    if (GM.IsValid() && !GM->AiTrainingResult.IsEmpty())
                                                        return FLinearColor(0.95f, 0.84f, 0.56f);
                                                    return FLinearColor(0.70f, 0.84f, 0.92f);
                                                })
                                            ]
                                        ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 4.0f, 0.0f, 0.0f)
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().FillWidth(1.15f).Padding(0.0f, 0.0f, 6.0f, 0.0f)
                                            [
                                                SNew(SBox).ToolTip(MakeAtelierToolTip(TEXT("上路试跑：让当前车手实车上路并与规则幽灵车对比；途中按 A/D/S 可随时救车示范，按 T 交还 AI，按 Esc 暂停或返回工坊。")))
                                                [
                                                    MakeAtelierButton(FText::FromString(TEXT("上路试跑")), true, [this]()
                                                    {
                                                        if (GM.IsValid())
                                                        {
                                                            PushAiStudioPrefsToHost();
                                                            GM->LaunchAiTrialOnScenario(AiScenarioId, AiSurfaceId, AiScenarioSupportsTraffic() ? AiTrainingTraffic : 0);
                                                        }
                                                        return FReply::Handled();
                                                    }, TEXT(""), 40.0f, TAttribute<bool>::CreateLambda([this]()
                                                    { return GM.IsValid() && GM->bBridgeConnected && !GM->IsAiTrainingBusy(); }))
                                                ]
                                            ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 6.0f, 0.0f)
                                            [
                                                SNew(SBox).ToolTip(MakeAtelierToolTip(TEXT("亲自示范：由你亲自跑一段当前赛道录制操作样本，返回后点「学习」让 AI 直接模仿你的走线与控速。")))
                                                [
                                                    MakeAtelierButton(FText::FromString(TEXT("亲自示范")), false, [this]()
                                                    {
                                                        if (GM.IsValid())
                                                        {
                                                            PushAiStudioPrefsToHost();
                                                            GM->LaunchAiDemoRecord(AiScenarioId, AiSurfaceId, AiScenarioSupportsTraffic() ? AiTrainingTraffic : 0);
                                                        }
                                                        return FReply::Handled();
                                                    }, TEXT(""), 40.0f, TAttribute<bool>::CreateLambda([this]()
                                                    { return GM.IsValid() && GM->bBridgeConnected && !GM->IsAiTrainingBusy(); }))
                                                ]
                                            ]
                                            + SHorizontalBox::Slot().FillWidth(1.1f).Padding(0.0f, 0.0f, 6.0f, 0.0f)
                                            [
                                                SNew(SBox)
                                                .ToolTip(MakeAtelierToolTipAttr(TAttribute<FText>::CreateLambda([this]()
                                                {
                                                    const int32 U = GM.IsValid() ? GM->GetUsableDemoCountForScenario(AiScenarioId) : 0;
                                                    const int32 All = GM.IsValid() ? (GM->AiTrainingDemoCount + GM->AiTrainingDaggerCount) : 0;
                                                    return FText::FromString(FString::Printf(
                                                        TEXT("学习示范（锚定 DAgger）：当前赛道可用 %d 帧（全库共 %d 帧，至少需 8 帧），采用安全自回放与 3 档信赖域择优微调，不退步才升级。"),
                                                        U, All));
                                                })))
                                                [
                                                    MakeAtelierButton(TAttribute<FText>::CreateLambda([this]()
                                                    {
                                                        const int32 N = GM.IsValid() ? GM->GetUsableDemoCountForScenario(AiScenarioId) : 0;
                                                        if (N >= 1000) return FText::FromString(FString::Printf(TEXT("学习(%.1fk)"), N / 1000.0f));
                                                        if (N > 0) return FText::FromString(FString::Printf(TEXT("学习(%d)"), N));
                                                        return FText::FromString(TEXT("学习示范"));
                                                    }), false, [this]()
                                                    {
                                                        if (GM.IsValid())
                                                        {
                                                            GM->SendJsonCommand(FString::Printf(
                                                                TEXT("{\"op\":\"absorb_dagger\",\"scenario_id\":\"%s\",\"surface_id\":\"%s\"}"),
                                                                *AiScenarioId, *AiSurfaceId));
                                                        }
                                                        return FReply::Handled();
                                                    }, TEXT(""), 40.0f, TAttribute<bool>::CreateLambda([this]()
                                                    {
                                                        return GM.IsValid() && !GM->IsAiTrainingBusy()
                                                            && GM->GetUsableDemoCountForScenario(AiScenarioId) >= 8;
                                                    }))
                                                ]
                                            ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 6.0f, 0.0f)
                                            [
                                                SNew(SBox).ToolTip(MakeAtelierToolTip(TEXT("驾照考评：在 5 项未见种子综合考场（干地/湿滑/S弯/山脊/突发险情）盲测并颁发铜/银/金/传奇驾照与五维雷达分。")))
                                                [
                                                    MakeAtelierButton(FText::FromString(TEXT("驾照考评")), false, [this]()
                                                    {
                                                        if (GM.IsValid()) GM->SendSimpleCommand(TEXT("run_ai_license"));
                                                        return FReply::Handled();
                                                    }, TEXT(""), 40.0f, TAttribute<bool>::CreateLambda([this]()
                                                    { return GM.IsValid() && GM->bBridgeConnected && !GM->IsAiTrainingBusy(); }))
                                                ]
                                            ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f)
                                            [
                                                SNew(SBox).ToolTip(MakeAtelierToolTip(TEXT("对比报告：导出 120 Hz 物理遥测与 HTML 图表，同条件重跑对比当前 AI 车手与规则基线的里程、均速、g-g 摩擦圆、侧偏角与平稳度。")))
                                                [
                                                    MakeAtelierButton(FText::FromString(TEXT("对比报告")), false, [this]()
                                                    {
                                                        if (GM.IsValid())
                                                        {
                                                            GM->SendJsonCommand(FString::Printf(
                                                                TEXT("{\"op\":\"export_ai_lab_report\",\"scenario_id\":\"%s\",\"surface_id\":\"%s\",\"traffic\":%d}"),
                                                                *AiScenarioId, *AiSurfaceId, AiScenarioSupportsTraffic() ? AiTrainingTraffic : 0));
                                                        }
                                                        return FReply::Handled();
                                                    }, TEXT(""), 40.0f, TAttribute<bool>::CreateLambda([this]()
                                                    { return GM.IsValid() && GM->bBridgeConnected && !GM->IsAiTrainingBusy(); }))
                                                ]
                                            ]
                                        ]
                                    ]
                                ]
                            ]
                        ]
                    ]
                    // 统一底部操作栏：左返回首页 + 座驾提示，右双核心行动按钮（赛道实时带教 + 金色 3D 群车进化 CTA）
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        MakeBottomFooter(
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 18.0f, 0.0f))
                            [
                                SNew(SBox).WidthOverride(134.0f)
                                [
                                    MakeAtelierButtonText(TEXT("‹  返回首页"), false, [this]()
                                    {
                                        if (GM.IsValid()) GM->NavigateTo(EAtelierScreen::Home);
                                        return FReply::Handled();
                                    }, TEXT(""), 48.0f)
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [
                                SNew(STextBlock)
                                .Text_Lambda([this]()
                                {
                                    return FText::FromString(bAiExpertLabMode
                                        ? TEXT("实验室模式  /  全参数实时生效  /  Esc 返回首页")
                                        : TEXT("点选左侧课题卡片  /  Esc 返回首页"));
                                })
                                .Font(FontRegular(13.0f)).ColorAndOpacity(DarkSub)
                            ],
                            SNew(SHorizontalBox)
                            .Visibility_Lambda([this]() { return bAiExpertLabMode ? EVisibility::Collapsed : EVisibility::Visible; })
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 12.0f, 0.0f))
                            [
                                SNew(SBox).WidthOverride(186.0f)
                                [
                                    MakeAtelierButton(
                                        FText::FromString(TEXT("赛道实时带教")),
                                        false,
                                        [this]()
                                        {
                                            if (GM.IsValid())
                                            {
                                                PushAiStudioPrefsToHost();
                                                if (const FAiChallengeItem* Ch = FindSelectedAiChallenge())
                                                {
                                                    GM->LaunchAiTrialOnScenario(Ch->ScenarioId, Ch->SurfaceId, Ch->Traffic);
                                                }
                                                else
                                                {
                                                    GM->LaunchAiTrialOnScenario(AiScenarioId, AiSurfaceId, AiScenarioSupportsTraffic() ? AiTrainingTraffic : 0);
                                                }
                                            }
                                            return FReply::Handled();
                                        },
                                        TEXT("atelier/icon-steering.png"),
                                        50.0f,
                                        TAttribute<bool>::CreateLambda([this]()
                                        { return GM.IsValid() && GM->bBridgeConnected && !GM->IsAiTrainingBusy(); }))
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [
                                SNew(SBox).WidthOverride(240.0f)
                                [
                                    MakeAtelierButton(
                                        FText::FromString(TEXT("3D 群车进化")),
                                        true,
                                        [this]()
                                        {
                                            if (GM.IsValid())
                                            {
                                                PushAiStudioPrefsToHost();
                                                if (const FAiChallengeItem* Ch = FindSelectedAiChallenge())
                                                {
                                                    GM->LaunchAiLiveEvolution(Ch->Id, Ch->ScenarioId, Ch->SurfaceId, AiRewardPreset, Ch->DefaultInitMode, Ch->Traffic);
                                                }
                                                else
                                                {
                                                    GM->LaunchAiLiveEvolution(TEXT("ch_first_curve"), TEXT("coast-club"), TEXT("dry"), AiRewardPreset, TEXT("scratch"), 0);
                                                }
                                            }
                                            return FReply::Handled();
                                        },
                                        TEXT("atelier/icon-trophy.png"),
                                        50.0f,
                                        TAttribute<bool>::CreateLambda([this]()
                                        { return GM.IsValid() && GM->bBridgeConnected && !GM->IsAiTrainingBusy(); }))
                                ]
                            ])
                    ]
                ];
        }

        TSharedRef<SWidget> MakeTopNavTab(const TCHAR* Label, bool bActive, TFunction<void()> OnClick)
        {
            return SNew(SButton)
                .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                .IsFocusable(false)
                .ContentPadding(FMargin(16.0f, 10.0f))
                .OnClicked_Lambda([OnClick]() { OnClick(); return FReply::Handled(); })
                [
                    SNew(SVerticalBox)
                    + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Center)
                    [
                        SNew(STextBlock)
                        .Text(FText::FromString(Label))
                        .Font(bActive ? FontBold(17.0f) : FontRegular(16.5f))
                        .ColorAndOpacity(bActive ? White : Soft)
                        .ShadowOffset(FVector2D(1.0f, 1.0f))
                        .ShadowColorAndOpacity(Shadow)
                    ]
                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 8.0f, 0.0f, 0.0f))
                    [
                        SNew(SBox).HeightOverride(3.0f)
                        [
                            SNew(SBorder)
                            .BorderImage(WhiteBox())
                            .BorderBackgroundColor(bActive ? Amber : FLinearColor(0, 0, 0, 0))
                        ]
                    ]
                ];
        }

        TSharedRef<SWidget> MakeHomeModeCard(
            int32 CardIdx,
            const TCHAR* Title,
            const TCHAR* Subtitle,
            const FString& ThumbRel,
            const TCHAR* BadgeText,
            bool bHighlightBadge = false)
        {

            TSharedPtr<SButton> Btn;
            SAssignNew(Btn, SButton)
                .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                .IsFocusable(false)
                .ContentPadding(FMargin(0.0f))
                .OnHovered_Lambda([this, CardIdx]() { if (GM.IsValid()) GM->HomeSelectedCard = CardIdx; })
                .OnClicked_Lambda([this, CardIdx]()
                {
                    if (GM.IsValid()) GM->ActivateHomeCard(CardIdx);
                    return FReply::Handled();
                });

            TWeakPtr<SButton> WeakBtn = Btn;
            Btn->SetContent(
                SNew(SBox).HeightOverride(92.0f)
                [
                    SNew(SBorder)
                    .BorderImage_Lambda([this, WeakBtn, CardIdx]() -> const FSlateBrush*
                    {
                        const bool bFocus = (WeakBtn.IsValid() && WeakBtn.Pin()->IsHovered())
                            || (GM.IsValid() && GM->HomeSelectedCard == CardIdx);
                        return bFocus ? &Surfaces().CardActive : &Surfaces().CardIdle;
                    })
                    .Padding(FMargin(8.0f, 6.0f, 12.0f, 6.0f))
                    [
                        SNew(SHorizontalBox)
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 12.0f, 0.0f))
                        [ MakeIcon(ThumbRel, 108.0f, 68.0f, FLinearColor(0.92f, 0.93f, 0.96f, 0.98f)) ]
                        + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                        [
                            SNew(SVerticalBox)
                            + SVerticalBox::Slot().AutoHeight()
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                [
                                    SNew(STextBlock)
                                    .Text(FText::FromString(Title))
                                    .Font(FontBold(17.0f))
                                    .ColorAndOpacity_Lambda([this, WeakBtn, CardIdx]() -> FSlateColor
                                    {
                                        const bool bFocus = (WeakBtn.IsValid() && WeakBtn.Pin()->IsHovered())
                                            || (GM.IsValid() && GM->HomeSelectedCard == CardIdx);
                                        return bFocus ? Amber : White;
                                    })
                                ]
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(8.0f, 0.0f, 0.0f, 0.0f))
                                [
                                    (BadgeText && BadgeText[0])
                                        ? MakePillBadge(
                                            FText::FromString(BadgeText),
                                            bHighlightBadge ? Amber : SteelBg,
                                            bHighlightBadge ? Ink : SteelText,
                                            10.0f)
                                        : StaticCastSharedRef<SWidget>(SNew(SSpacer))
                                ]
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                            [
                                SNew(STextBlock)
                                .Text(FText::FromString(Subtitle))
                                .Font(FontRegular(13.5f))
                                .ColorAndOpacity(DarkSub)
                                .AutoWrapText(true)
                            ]
                        ]
                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(8.0f, 0.0f, 2.0f, 0.0f))
                        [
                            SNew(STextBlock)
                            .Text(FText::FromString(TEXT("›")))
                            .Font(FontBold(22.0f))
                            .ColorAndOpacity_Lambda([this, WeakBtn, CardIdx]() -> FSlateColor
                            {
                                const bool bFocus = (WeakBtn.IsValid() && WeakBtn.Pin()->IsHovered())
                                    || (GM.IsValid() && GM->HomeSelectedCard == CardIdx);
                                return bFocus ? Amber : DarkSub;
                            })
                        ]
                    ]
                ]
            );
            return Btn.ToSharedRef();
        }

        TSharedRef<SWidget> MakeBottomFooter(TSharedRef<SWidget> LeftContent, TSharedRef<SWidget> RightContent)
        {
            return SNew(SBox).HeightOverride(76.0f)
            [
                SNew(SBorder)
                .BorderImage(&Surfaces().Bar)
                .Padding(FMargin(32.0f, 12.0f))
                .VAlign(VAlign_Center)
                [
                    SNew(SHorizontalBox)
                    + SHorizontalBox::Slot().FillWidth(1.0f).HAlign(HAlign_Left).VAlign(VAlign_Center)[ LeftContent ]
                    + SHorizontalBox::Slot().AutoWidth().HAlign(HAlign_Right).VAlign(VAlign_Center)[ RightContent ]
                ]
            ];
        }

        TSharedRef<SWidget> MakeSubPageTopBar(const TCHAR* PageTitle, TSharedRef<SWidget> RightWidget)
        {
            return SNew(SBox).HeightOverride(72.0f)
            [
                SNew(SBorder)
                .BorderImage(&Surfaces().Bar)
                .Padding(FMargin(32.0f, 0.0f))
                .VAlign(VAlign_Center)
                [
                    SNew(SHorizontalBox)
                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                    [ MakeWordmark(196.0f, 36.0f) ]
                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(18.0f, 0.0f))
                    [ SNew(SBox).WidthOverride(1.5f).HeightOverride(26.0f)[ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge) ] ]
                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                    [
                        SNew(SVerticalBox)
                        + SVerticalBox::Slot().AutoHeight()
                        [ SNew(STextBlock).Text(FText::FromString(PageTitle)).Font(FontBold(19.0f)).ColorAndOpacity(White) ]
                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                        [ SNew(SBox).WidthOverride(64.0f).HeightOverride(3.0f)[ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(Amber) ] ]
                    ]
                    + SHorizontalBox::Slot().FillWidth(1.0f)[ SNew(SSpacer) ]
                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)[ RightWidget ]
                ]
            ];
        }

        // =========================================================================
        // Screen 0: 落日海岸工坊主页（Home：零重复入口、零开发文案）
        // =========================================================================
        TSharedRef<SWidget> BuildHomeScreen()
        {
            return SNew(SVerticalBox)
                .Visibility_Lambda([this]()
                {
                    return (GM.IsValid() && GM->RacePhaseCode == 0 && GM->CurrentScreen == EAtelierScreen::Home)
                        ? EVisibility::Visible : EVisibility::Collapsed;
                })
                + SVerticalBox::Slot().FillHeight(1.0f)
                [
                    SNew(SHorizontalBox)
                    // 左侧 70% 实车展台
                    + SHorizontalBox::Slot().FillWidth(1.0f)
                    [
                        SNew(SOverlay)
                        + SOverlay::Slot().HAlign(HAlign_Fill).VAlign(VAlign_Top)
                        [
                            MakeShowroomTopBar(TAttribute<FText>::CreateLambda([this]()
                            {
                                if (!GM.IsValid()) return FText::FromString(TEXT("沿海冲刺"));
                                return FText::FromString(FString::Printf(TEXT("%s  ·  %s"), *GM->ActiveMapName, *GM->ActiveMapTheme));
                            }),
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().AutoWidth()
                                [ MakeTopNavTab(TEXT("主页"), true, []() {}) ]
                                + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(20.0f, 0.0f, 0.0f, 0.0f))
                                [ MakeTopNavTab(TEXT("海岸车库"), false, [this]() { if (GM.IsValid()) GM->OpenGarageFrom(EAtelierScreen::Home); }) ]
                                + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(12.0f, 0.0f, 0.0f, 0.0f))
                                [ MakeTopNavTab(TEXT("AI 训练"), false, [this]() { if (GM.IsValid()) GM->OpenAiTraining(); }) ]
                                + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(20.0f, 0.0f, 0.0f, 0.0f))
                                [ MakeTopNavTab(TEXT("系统设置"), false, [this]()
                                {
                                    if (GM.IsValid())
                                    {
                                        GM->SettingsCategory = 0;
                                        GM->NavigateTo(EAtelierScreen::Settings);
                                    }
                                }) ])
                        ]
                        // 左下角当前车辆信息卡
                        + SOverlay::Slot().HAlign(HAlign_Left).VAlign(VAlign_Bottom).Padding(FMargin(28.0f, 0.0f, 0.0f, 18.0f))
                        [
                            SNew(SBox).WidthOverride(500.0f).HeightOverride(112.0f)
                            [
                                SNew(SBorder)
                                .BorderImage(&Surfaces().VehicleStrip)
                                .Padding(FMargin(20.0f, 12.0f, 16.0f, 12.0f))
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("当前车辆"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(10.0f, 0.0f, 0.0f, 0.0f))
                                            [
                                                MakePillBadge(
                                                    TAttribute<FText>::CreateLambda([this]()
                                                    {
                                                        return FText::FromString(GM.IsValid()
                                                            ? FString::Printf(TEXT("%s %d"), *GM->ActiveCarPiLetter, GM->ActiveCarPiScore)
                                                            : TEXT("B 620"));
                                                    }),
                                                    SteelBg, SteelText, 12.5f, true)
                                            ]
                                        ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 2.0f))
                                        [
                                            SNew(STextBlock)
                                            .Text_Lambda([this]() { return FText::FromString(GM.IsValid() ? GM->ActiveCarName : TEXT("GR86 Premium")); })
                                            .Font(FontBold(22.0f)).ColorAndOpacity(White)
                                        ]
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(STextBlock)
                                            .Text_Lambda([this]()
                                            {
                                                if (!GM.IsValid()) return FText::GetEmpty();
                                                return FText::FromString(FString::Printf(TEXT("%d kW  |  %d kg  |  %s"),
                                                    GM->ActiveCarPowerKw, GM->ActiveCarMassKg, *GM->ActiveCarCategory));
                                            })
                                            .Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub)
                                        ]
                                    ]
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(10.0f, 0.0f, 0.0f, 0.0f))
                                    [ SAssignNew(HomeMiniCarHost, SBox).WidthOverride(158.0f).HeightOverride(86.0f) ]
                                ]
                            ]
                        ]
                    ]

                    // 右侧 30% 拉丝黑曜石出发面板（仅保留 3 枚互斥游玩模式卡片，零重复）
                    + SHorizontalBox::Slot().AutoWidth()
                    [
                        SNew(SBox).WidthOverride(468.0f)
                        [
                            SNew(SBorder)
                            .BorderImage(&Surfaces().Dock)
                            .Padding(FMargin(32.0f, 18.0f, 28.0f, 18.0f))
                            [
                                SNew(SVerticalBox)
                                // 右上角简洁赛季星级与积分徽章
                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right)
                                [
                                    SNew(SBorder)
                                    .BorderImage(&Surfaces().Ghost)
                                    .BorderBackgroundColor(FLinearColor::White)
                                    .Padding(FMargin(14.0f, 8.0f))
                                    [
                                        SNew(STextBlock)
                                        .Text_Lambda([this]()
                                        {
                                            if (!GM.IsValid()) return FText::FromString(TEXT("★ 0 / 18   ·   0 积分"));
                                            return FText::FromString(FString::Printf(TEXT("★ %d / 18   ·   %d 积分"),
                                                GM->TotalCareerStars, GM->TotalCareerCredits));
                                        })
                                        .Font(FontBold(13.5f)).ColorAndOpacity(Amber)
                                    ]
                                ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 14.0f, 0.0f, 20.0f))
                                [ SNew(SBox).HeightOverride(1.0f)[ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge) ] ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 14.0f))
                                [ SNew(STextBlock).Text(FText::FromString(TEXT("出发方式"))).Font(FontBold(26.0f)).ColorAndOpacity(White) ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 12.0f))
                                [ MakeHomeModeCard(0, TEXT("生涯赛事"), TEXT("3 章节 · 6 场赛季挑战"), TEXT("atelier/thumb-career.png"), TEXT("推荐")) ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 12.0f))
                                [ MakeHomeModeCard(1, TEXT("无限高速"), TEXT("三主题高速\n车流巡航与 5 km 挑战"), TEXT("atelier/thumb-highway.png"), TEXT("无限"), true) ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 12.0f))
                                [ MakeHomeModeCard(2, TEXT("自由探索"), TEXT("9 条山海路线\n自由驾驶与赏景"), TEXT("atelier/thumb-free.png"), TEXT("9 图")) ]
                                + SVerticalBox::Slot().FillHeight(1.0f)[ SNew(SSpacer) ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 14.0f))
                                [ SNew(SBox).HeightOverride(1.0f)[ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge) ] ]
                                // 底部行动行：一键快速出赛推荐赛事 + 退出
                                + SVerticalBox::Slot().AutoHeight()
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(0.0f, 0.0f, 10.0f, 0.0f))
                                    [
                                        MakeAtelierButton(
                                            TAttribute<FText>::CreateLambda([this]()
                                            {
                                                if (GM.IsValid() && (GM->bLevelTransitioning || GM->bLaunchingRun))
                                                {
                                                    return FText::FromString(TEXT("载入中…"));
                                                }
                                                const FString RecName = GM.IsValid() ? GM->RecommendedEventName : TEXT("沿海冲刺");
                                                return FText::FromString(FString::Printf(TEXT("快速出赛 · %s"), *RecName));
                                            }),
                                            true,
                                            [this]()
                                            {
                                                if (GM.IsValid()) GM->StartCareerEvent(GM->RecommendedEventId);
                                                return FReply::Handled();
                                            },
                                            TEXT("atelier/icon-steering.png"),
                                            58.0f,
                                            TAttribute<bool>::CreateLambda([this]() { return !GM.IsValid() || (!GM->bLaunchingRun && !GM->bLevelTransitioning); }))
                                    ]
                                    + SHorizontalBox::Slot().AutoWidth()
                                    [
                                        SNew(SBox).WidthOverride(104.0f)
                                        [
                                            MakeAtelierButtonText(TEXT("退出"), false, [this]()
                                            {
                                                PushAiStudioPrefsToHost();
                                                if (GM.IsValid()) GM->RequestQuitGame();
                                                return FReply::Handled();
                                            }, TEXT(""), 58.0f)
                                        ]
                                    ]
                                ]
                            ]
                        ]
                    ]
                ]
                + SVerticalBox::Slot().AutoHeight()
                [
                    MakeBottomFooter(
                        SNew(STextBlock)
                        .Text_Lambda([this]()
                        {
                            if (GM.IsValid() && !GM->StatusNotice.IsEmpty()) return FText::FromString(GM->StatusNotice);
                            return FText::FromString(TEXT("↑ ↓ 选择   Enter 确认   N 切电台   B 切歌   M 静音"));
                        })
                        .Font(FontRegular(13.0f)).ColorAndOpacity(DarkSub),
                        SNew(STextBlock)
                        .Text_Lambda([this]()
                        {
                            if (!GM.IsValid()) return FText::GetEmpty();
                            return FText::FromString(FString::Printf(TEXT("电台：%s  ·  %s"),
                                *GM->RadioName, GM->DrivingModeStr == TEXT("simulation") ? TEXT("困难模拟") : TEXT("游戏驾驶")));
                        })
                        .Font(FontRegular(13.0f)).ColorAndOpacity(Soft))
                ];
        }

        // =========================================================================
        // Screen 1: 第一季 · 海岸生涯赛事板（CareerBoard）
        // =========================================================================
        TSharedRef<SWidget> BuildCareerBoardScreen()
        {
            const TCHAR* ChapterNames[3] = { TEXT("初次上路"), TEXT("俱乐部挑战"), TEXT("海岸杯") };

            TSharedRef<SHorizontalBox> ChapterTabs = SNew(SHorizontalBox);
            for (int32 c = 0; c < 3; ++c)
            {
                ChapterTabs->AddSlot().FillWidth(1.0f).Padding(FMargin(0.0f, 0.0f, c < 2 ? 8.0f : 0.0f, 0.0f))
                [
                    SNew(SButton)
                    .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                    .IsFocusable(false)
                    .ContentPadding(FMargin(0.0f))
                    .OnClicked_Lambda([this, c]()
                    {
                        if (GM.IsValid())
                        {
                            GM->BoardChapter = c;
                            for (const FSimEventItem& Ev : GM->CareerEvents)
                            {
                                if (Ev.Chapter == c)
                                {
                                    GM->SelectedEventId = Ev.Id;
                                    break;
                                }
                            }
                            GM->SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                            ++GM->StateRevision;
                        }
                        return FReply::Handled();
                    })
                    [
                        SNew(SBox).HeightOverride(42.0f)
                        [
                            SNew(SBorder)
                            .BorderImage_Lambda([this, c]() -> const FSlateBrush*
                            {
                                const bool bAct = GM.IsValid() && GM->BoardChapter == c;
                                return bAct ? &Surfaces().CardActive : &Surfaces().Ghost;
                            })
                            .HAlign(HAlign_Center).VAlign(VAlign_Center)
                            [
                                SNew(STextBlock)
                                .Text(FText::FromString(ChapterNames[c]))
                                .Font(FontBold(14.5f))
                                .ColorAndOpacity_Lambda([this, c]() -> FSlateColor
                                {
                                    return (GM.IsValid() && GM->BoardChapter == c) ? Amber : Soft;
                                })
                            ]
                        ]
                    ]
                ];
            }

            return SNew(SBorder)
                .Visibility_Lambda([this]()
                {
                    return (GM.IsValid() && GM->RacePhaseCode == 0 && GM->CurrentScreen == EAtelierScreen::CareerBoard)
                        ? EVisibility::Visible : EVisibility::Collapsed;
                })
                .BorderImage(WhiteBox())
                .BorderBackgroundColor(Backdrop)
                .Padding(FMargin(0.0f))
                [
                    SNew(SVerticalBox)
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        MakeSubPageTopBar(TEXT("生涯赛事"),
                            MakePillBadge(
                                TAttribute<FText>::CreateLambda([this]()
                                {
                                    return FText::FromString(FString::Printf(TEXT("★  %d / 18 星"), GM.IsValid() ? GM->TotalCareerStars : 0));
                                }),
                                Obsidian, Amber, 14.5f))
                    ]
                    + SVerticalBox::Slot().FillHeight(1.0f).Padding(FMargin(32.0f, 18.0f, 32.0f, 16.0f))
                    [
                        SNew(SHorizontalBox)
                        + SHorizontalBox::Slot().FillWidth(0.42f).Padding(FMargin(0.0f, 0.0f, 22.0f, 0.0f))
                        [
                            SNew(SVerticalBox)
                            + SVerticalBox::Slot().AutoHeight()
                            [ SNew(STextBlock).Text(FText::FromString(TEXT("第一季  /  章节选择"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 2.0f, 0.0f, 12.0f))
                            [ SNew(STextBlock).Text(FText::FromString(TEXT("海岸生涯"))).Font(FontBold(26.0f)).ColorAndOpacity(White) ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 14.0f))
                            [ ChapterTabs ]
                            + SVerticalBox::Slot().FillHeight(1.0f)
                            [
                                SNew(SScrollBox)
                                + SScrollBox::Slot()[ SAssignNew(BoardEventsBox, SVerticalBox) ]
                            ]
                        ]
                        + SHorizontalBox::Slot().FillWidth(0.58f)
                        [
                            SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge).Padding(FMargin(1.0f))
                            [
                                SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(ObsidianDeep)
                                [
                                    SNew(SVerticalBox)
                                    + SVerticalBox::Slot().FillHeight(0.58f)
                                    [
                                        SNew(SOverlay)
                                        + SOverlay::Slot()[ SAssignNew(BoardPreviewPhotoHost, SBox) ]
                                        + SOverlay::Slot().VAlign(VAlign_Bottom)
                                        [
                                            SNew(SBorder)
                                            .BorderImage(WhiteBox())
                                            .BorderBackgroundColor(FLinearColor(0.007f, 0.010f, 0.018f, 0.86f))
                                            .Padding(FMargin(24.0f, 14.0f))
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Left).Padding(FMargin(0.0f, 0.0f, 0.0f, 6.0f))
                                                [
                                                    MakePillBadge(
                                                        TAttribute<FText>::CreateLambda([this]()
                                                        {
                                                            const FSimEventItem* Ev = GM.IsValid() ? GM->FindEventById(GM->SelectedEventId) : nullptr;
                                                            if (Ev && !Ev->MapTheme.IsEmpty())
                                                            {
                                                                return FText::FromString(FString::Printf(TEXT("%s  ·  %s"), *Ev->MapName, *Ev->MapTheme));
                                                            }
                                                            if (Ev && !Ev->MapId.IsEmpty() && GM.IsValid())
                                                            {
                                                                if (const FSimMapItem* M = GM->FindMapById(Ev->MapId))
                                                                {
                                                                    return FText::FromString(FString::Printf(TEXT("%s  ·  %s"), *M->Name, *M->Theme));
                                                                }
                                                            }
                                                            return FText::FromString(TEXT("午后晴海悬崖"));
                                                        }),
                                                        Obsidian, Amber, 11.5f)
                                                ]
                                                + SVerticalBox::Slot().AutoHeight()
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        const FSimEventItem* Ev = GM.IsValid() ? GM->FindEventById(GM->SelectedEventId) : nullptr;
                                                        return FText::FromString(Ev ? Ev->Name : TEXT("沿海冲刺"));
                                                    })
                                                    .Font(FontBold(30.0f)).ColorAndOpacity(White)
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        const FSimEventItem* Ev = GM.IsValid() ? GM->FindEventById(GM->SelectedEventId) : nullptr;
                                                        return FText::FromString(Ev ? Ev->Goal : TEXT("完成900米沿海组合弯"));
                                                    })
                                                    .Font(FontRegular(15.0f)).ColorAndOpacity(Soft)
                                                ]
                                            ]
                                        ]
                                    ]
                                    + SVerticalBox::Slot().FillHeight(0.42f).Padding(FMargin(24.0f, 16.0f))
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 12.0f))
                                        [
                                            SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonCard).Padding(FMargin(16.0f, 12.0f))
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight()
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("驾驶要领"))).Font(FontBold(13.0f)).ColorAndOpacity(Amber) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        const FSimEventItem* Ev = GM.IsValid() ? GM->FindEventById(GM->SelectedEventId) : nullptr;
                                                        return FText::FromString(Ev ? Ev->Tip : TEXT("入弯前刹车，出弯再加速。"));
                                                    })
                                                    .Font(FontRegular(14.5f)).ColorAndOpacity(White).AutoWrapText(true)
                                                ]
                                            ]
                                        ]
                                        + SVerticalBox::Slot().FillHeight(1.0f)[ SNew(SSpacer) ]
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().FillWidth(1.0f)
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight()
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("出赛车辆"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]() { return FText::FromString(GM.IsValid() ? GM->ActiveCarName : TEXT("GR86 Premium")); })
                                                    .Font(FontBold(18.0f)).ColorAndOpacity(White)
                                                ]
                                            ]
                                            + SHorizontalBox::Slot().AutoWidth().HAlign(HAlign_Right)
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right)
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("赛段指标"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right).Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        const FSimEventItem* Ev = GM.IsValid() ? GM->FindEventById(GM->SelectedEventId) : nullptr;
                                                        if (!Ev) return FText::FromString(TEXT("900 m  ·  金牌 55 s"));
                                                        if (Ev->Kind == TEXT("parking"))
                                                        {
                                                            return FText::FromString(FString::Printf(TEXT("%.0f m  ·  限时 %.0f s  ·  金牌 ≤ %.0f m"), Ev->Distance, Ev->Limit, Ev->Gold));
                                                        }
                                                        if (Ev->Kind == TEXT("slalom"))
                                                        {
                                                            return FText::FromString(FString::Printf(TEXT("%.0f m  ·  限时 %.0f s  ·  金牌 全门 ≤ %.0f s"), Ev->Distance, Ev->Limit, Ev->Gold));
                                                        }
                                                        return FText::FromString(FString::Printf(TEXT("%.0f m  ·  限时 %.0f s  ·  金牌 %.0f s"), Ev->Distance, Ev->Limit, Ev->Gold));
                                                    })
                                                    .Font(FontBold(16.5f)).ColorAndOpacity(Amber)
                                                ]
                                            ]
                                        ]
                                    ]
                                ]
                            ]
                        ]
                    ]
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        MakeBottomFooter(
                            SNew(SBox).WidthOverride(134.0f)
                            [
                                MakeAtelierButtonText(TEXT("‹  返回首页"), false, [this]()
                                {
                                    if (GM.IsValid()) GM->NavigateTo(EAtelierScreen::Home);
                                    return FReply::Handled();
                                }, TEXT(""), 48.0f)
                            ],
                            SNew(SBox).WidthOverride(216.0f)
                            [
                                MakeAtelierButtonText(TEXT("进入赛前简报"), true, [this]()
                                {
                                    if (GM.IsValid()) GM->NavigateTo(EAtelierScreen::CareerBrief);
                                    return FReply::Handled();
                                }, TEXT("atelier/icon-steering.png"), 50.0f)
                            ])
                    ]
                ];
        }

        // =========================================================================
        // Screen 2: 赛前简报（CareerBrief）
        // =========================================================================
        TSharedRef<SWidget> BuildCareerBriefScreen()
        {
            return SNew(SBorder)
                .Visibility_Lambda([this]()
                {
                    return (GM.IsValid() && GM->RacePhaseCode == 0 && GM->CurrentScreen == EAtelierScreen::CareerBrief)
                        ? EVisibility::Visible : EVisibility::Collapsed;
                })
                .BorderImage(WhiteBox())
                .BorderBackgroundColor(Backdrop)
                [
                    SNew(SVerticalBox)
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        MakeSubPageTopBar(TEXT("赛前简报"),
                            MakePillBadge(
                                TAttribute<FText>::CreateLambda([this]()
                                {
                                    return FText::FromString(FString::Printf(TEXT("★  %d / 18 星"), GM.IsValid() ? GM->TotalCareerStars : 0));
                                }),
                                Obsidian, Amber, 14.5f))
                    ]
                    + SVerticalBox::Slot().FillHeight(1.0f).Padding(FMargin(32.0f, 18.0f, 32.0f, 16.0f))
                    [
                        SNew(SHorizontalBox)
                        + SHorizontalBox::Slot().FillWidth(0.56f).Padding(FMargin(0.0f, 0.0f, 22.0f, 0.0f))
                        [
                            SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge).Padding(FMargin(1.0f))
                            [
                                SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(ObsidianDeep)
                                [
                                    SNew(SVerticalBox)
                                    + SVerticalBox::Slot().FillHeight(0.72f)
                                    [ SAssignNew(BriefPhotoHost, SBox) ]
                                    + SVerticalBox::Slot().FillHeight(0.28f).Padding(FMargin(24.0f, 16.0f))
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().AutoWidth()
                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("赛前提示"))).Font(FontBold(14.0f)).ColorAndOpacity(Amber) ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f)[ SNew(SSpacer) ]
                                            + SHorizontalBox::Slot().AutoWidth()
                                            [
                                                SNew(STextBlock)
                                                .Text_Lambda([this]()
                                                {
                                                    const FSimEventItem* Ev = GM.IsValid() ? GM->FindEventById(GM->SelectedEventId) : nullptr;
                                                    return FText::FromString(Ev ? FString::Printf(TEXT("终点  %.0f m  ·  时限 %.0f s"), Ev->Distance, Ev->Limit) : TEXT("终点  900 m"));
                                                })
                                                .Font(FontBold(14.0f)).ColorAndOpacity(SteelText)
                                            ]
                                        ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 8.0f, 0.0f, 0.0f))
                                        [
                                            SNew(STextBlock)
                                            .Text_Lambda([this]()
                                            {
                                                const FSimEventItem* Ev = GM.IsValid() ? GM->FindEventById(GM->SelectedEventId) : nullptr;
                                                return FText::FromString(Ev ? Ev->Tip : TEXT("长右弯后接紧凑左右弯，入弯前刹车，出弯再加速。"));
                                            })
                                            .Font(FontRegular(15.5f)).ColorAndOpacity(White).AutoWrapText(true)
                                        ]
                                    ]
                                ]
                            ]
                        ]
                        + SHorizontalBox::Slot().FillWidth(0.44f)
                        [
                            SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge).Padding(FMargin(1.0f))
                            [
                                SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(ObsidianDeep).Padding(FMargin(26.0f, 22.0f))
                                [
                                    SNew(SVerticalBox)
                                    + SVerticalBox::Slot().AutoHeight()
                                    [
                                        SNew(SHorizontalBox)
                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                        [ SNew(STextBlock).Text(FText::FromString(TEXT("生涯赛事  /  赛前简报"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                        + SHorizontalBox::Slot().FillWidth(1.0f)[ SNew(SSpacer) ]
                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                        [
                                            MakePillBadge(
                                                TAttribute<FText>::CreateLambda([this]()
                                                {
                                                    const FSimEventItem* Ev = GM.IsValid() ? GM->FindEventById(GM->SelectedEventId) : nullptr;
                                                    if (Ev && !Ev->MapTheme.IsEmpty())
                                                    {
                                                        return FText::FromString(Ev->MapTheme);
                                                    }
                                                    if (Ev && !Ev->MapId.IsEmpty() && GM.IsValid())
                                                    {
                                                        if (const FSimMapItem* M = GM->FindMapById(Ev->MapId))
                                                        {
                                                            return FText::FromString(M->Theme);
                                                        }
                                                    }
                                                    return FText::FromString(TEXT("午后晴海悬崖"));
                                                }),
                                                Obsidian, Amber, 11.5f)
                                        ]
                                    ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 4.0f))
                                    [
                                        SNew(STextBlock)
                                        .Text_Lambda([this]()
                                        {
                                            const FSimEventItem* Ev = GM.IsValid() ? GM->FindEventById(GM->SelectedEventId) : nullptr;
                                            return FText::FromString(Ev ? Ev->Name : TEXT("沿海冲刺"));
                                        })
                                        .Font(FontBold(30.0f)).ColorAndOpacity(White)
                                    ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 16.0f))
                                    [
                                        SNew(STextBlock)
                                        .Text_Lambda([this]()
                                        {
                                            const FSimEventItem* Ev = GM.IsValid() ? GM->FindEventById(GM->SelectedEventId) : nullptr;
                                            return FText::FromString(Ev ? Ev->Goal : TEXT("完成900米沿海组合弯"));
                                        })
                                        .Font(FontRegular(14.5f)).ColorAndOpacity(Soft)
                                    ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 16.0f))
                                    [
                                        SNew(SBorder)
                                        .BorderImage(&Surfaces().CardIdle)
                                        .Padding(FMargin(14.0f, 10.0f))
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight()
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("出赛车辆"))).Font(FontRegular(13.0f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 2.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]() { return FText::FromString(GM.IsValid() ? GM->ActiveCarName : TEXT("GR86 Premium")); })
                                                    .Font(FontBold(17.5f)).ColorAndOpacity(White)
                                                ]
                                            ]
                                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                            [
                                                MakePillBadge(
                                                    TAttribute<FText>::CreateLambda([this]()
                                                    {
                                                        return FText::FromString(GM.IsValid()
                                                            ? FString::Printf(TEXT("%s %d"), *GM->ActiveCarPiLetter, GM->ActiveCarPiScore)
                                                            : TEXT("B 620"));
                                                    }),
                                                    SteelBg, SteelText, 13.0f, true)
                                            ]
                                        ]
                                    ]
                                    + SVerticalBox::Slot().AutoHeight()
                                    [ SAssignNew(BriefMedalsBox, SVerticalBox) ]
                                    + SVerticalBox::Slot().FillHeight(1.0f)[ SNew(SSpacer) ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 12.0f, 0.0f, 10.0f))
                                    [
                                        SNew(STextBlock)
                                        .Text(FText::FromString(TEXT("碰撞、复位或驶离赛道将结束本场挑战。")))
                                        .Font(FontRegular(13.0f)).ColorAndOpacity(DarkSub).AutoWrapText(true)
                                    ]
                                    + SVerticalBox::Slot().AutoHeight()
                                    [ SNew(SBox).HeightOverride(1.0f)[ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge) ] ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 12.0f, 0.0f, 0.0f))
                                    [
                                        SNew(SHorizontalBox)
                                        + SHorizontalBox::Slot().FillWidth(1.0f)
                                        [
                                            SNew(SVerticalBox)
                                            + SVerticalBox::Slot().AutoHeight()
                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("个人最佳"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 3.0f, 0.0f, 0.0f))
                                            [
                                                SNew(STextBlock)
                                                .Text_Lambda([this]()
                                                {
                                                    const FSimEventItem* Ev = GM.IsValid() ? GM->FindEventById(GM->SelectedEventId) : nullptr;
                                                    if (Ev && Ev->bHasBest)
                                                    {
                                                        return FText::FromString(FString::Printf(TEXT("%.2f 秒  %s"), Ev->BestSeconds, *FormatStars(Ev->BestStars)));
                                                    }
                                                    return FText::FromString(TEXT("尚未完赛"));
                                                })
                                                .Font(FontBold(18.0f)).ColorAndOpacity(SteelText)
                                            ]
                                        ]
                                        + SHorizontalBox::Slot().AutoWidth().HAlign(HAlign_Right)
                                        [
                                            SNew(SVerticalBox)
                                            + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right)
                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("赛道长度"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                            + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right).Padding(FMargin(0.0f, 3.0f, 0.0f, 0.0f))
                                            [
                                                SNew(STextBlock)
                                                .Text_Lambda([this]()
                                                {
                                                    const FSimEventItem* Ev = GM.IsValid() ? GM->FindEventById(GM->SelectedEventId) : nullptr;
                                                    return FText::FromString(FString::Printf(TEXT("%.0f 米"), Ev ? Ev->Distance : 900.0));
                                                })
                                                .Font(FontBold(17.0f)).ColorAndOpacity(Amber)
                                            ]
                                        ]
                                    ]
                                ]
                            ]
                        ]
                    ]
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        MakeBottomFooter(
                            SNew(SBox).WidthOverride(138.0f)
                            [
                                MakeAtelierButtonText(TEXT("‹  返回赛事"), false, [this]()
                                {
                                    if (GM.IsValid()) GM->NavigateTo(EAtelierScreen::CareerBoard);
                                    return FReply::Handled();
                                }, TEXT(""), 48.0f)
                            ],
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(0.0f, 0.0f, 12.0f, 0.0f))
                            [
                                SNew(SBox).WidthOverride(168.0f)
                                [
                                    MakeAtelierButtonText(TEXT("调整车辆"), false, [this]()
                                    {
                                        if (GM.IsValid()) GM->OpenGarageFrom(EAtelierScreen::CareerBrief);
                                        return FReply::Handled();
                                    }, TEXT("atelier/icon-sliders.png"), 50.0f)
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth()
                            [
                                SNew(SBox).WidthOverride(232.0f)
                                [
                                    MakeAtelierButton(
                                        TAttribute<FText>::CreateLambda([this]()
                                        {
                                            if (GM.IsValid() && (GM->bLevelTransitioning || GM->bLaunchingRun))
                                            {
                                                return FText::FromString(TEXT("载入中…"));
                                            }
                                            return FText::FromString(TEXT("开始挑战"));
                                        }),
                                        true,
                                        [this]()
                                        {
                                            const FSimEventItem* Ev = GM.IsValid() ? GM->FindEventById(GM->SelectedEventId) : nullptr;
                                            if (GM.IsValid() && Ev)
                                            {
                                                GM->StartCareerEvent(Ev->Id);
                                            }
                                            return FReply::Handled();
                                        },
                                        TEXT("atelier/icon-steering.png"),
                                        50.0f,
                                        TAttribute<bool>::CreateLambda([this]()
                                        {
                                            if (!GM.IsValid() || GM->bLaunchingRun || GM->bLevelTransitioning) return false;
                                            return GM->FindEventById(GM->SelectedEventId) != nullptr;
                                        }))
                                ]
                            ])
                    ]
                ];
        }

        // =========================================================================
        // Screen 2.5: 自由探索 · 全地图选择（MapSelect：8 张风格迥异的主题地图）
        // =========================================================================
        TSharedRef<SWidget> BuildMapSelectScreen()
        {
            return SNew(SBorder)
                .Visibility_Lambda([this]()
                {
                    return (GM.IsValid() && GM->RacePhaseCode == 0 && GM->CurrentScreen == EAtelierScreen::MapSelect)
                        ? EVisibility::Visible : EVisibility::Collapsed;
                })
                .BorderImage(WhiteBox())
                .BorderBackgroundColor(Backdrop)
                .Padding(FMargin(0.0f))
                [
                    SNew(SVerticalBox)
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        MakeSubPageTopBar(TEXT("自由探索 · 全地图选择"),
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 12.0f, 0.0f))
                            [
                                MakePillBadge(
                                    TAttribute<FText>::CreateLambda([this]()
                                    {
                                        return FText::FromString(FString::Printf(TEXT("当前所在：%s"), GM.IsValid() ? *GM->ActiveMapName : TEXT("沿海冲刺")));
                                    }),
                                    Obsidian, Amber, 13.5f)
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [
                                SNew(SBox).WidthOverride(132.0f)
                                [
                                    MakeAtelierButtonText(TEXT("海岸车库"), false, [this]()
                                    {
                                        if (GM.IsValid()) GM->OpenGarageFrom(EAtelierScreen::MapSelect);
                                        return FReply::Handled();
                                    }, TEXT(""), 40.0f)
                                ]
                            ])
                    ]
                    + SVerticalBox::Slot().FillHeight(1.0f).Padding(FMargin(32.0f, 18.0f, 32.0f, 16.0f))
                    [
                        SNew(SHorizontalBox)
                        // 左侧 60%：8 张风格地图 2 列 × 4 行网格
                        + SHorizontalBox::Slot().FillWidth(0.60f).Padding(FMargin(0.0f, 0.0f, 22.0f, 0.0f))
                        [
                            SNew(SVerticalBox)
                            + SVerticalBox::Slot().AutoHeight()
                            [
                                SNew(STextBlock)
                                .Text_Lambda([this]()
                                {
                                    const int32 Count = GM.IsValid() ? GM->MapCatalog.Num() : 9;
                                    return FText::FromString(FString::Printf(TEXT("自由驾驶与赏景  /  %d 张主题场景"), Count));
                                })
                                .Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub)
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 2.0f, 0.0f, 12.0f))
                            [ SNew(STextBlock).Text(FText::FromString(TEXT("选择探索目的地"))).Font(FontBold(26.0f)).ColorAndOpacity(White) ]
                            + SVerticalBox::Slot().FillHeight(1.0f)
                            [
                                SNew(SScrollBox)
                                + SScrollBox::Slot()[ SAssignNew(MapGridBox, SVerticalBox) ]
                            ]
                        ]
                        // 右侧 40%：选中地图实景大图与细节卡
                        + SHorizontalBox::Slot().FillWidth(0.40f)
                        [
                            SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge).Padding(FMargin(1.0f))
                            [
                                SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(ObsidianDeep)
                                [
                                    SNew(SVerticalBox)
                                    + SVerticalBox::Slot().FillHeight(0.56f)
                                    [
                                        SNew(SOverlay)
                                        + SOverlay::Slot()[ SAssignNew(MapPreviewPhotoHost, SBox) ]
                                        + SOverlay::Slot().VAlign(VAlign_Bottom)
                                        [
                                            SNew(SBorder)
                                            .BorderImage(WhiteBox())
                                            .BorderBackgroundColor(FLinearColor(0.007f, 0.010f, 0.018f, 0.86f))
                                            .Padding(FMargin(22.0f, 14.0f))
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Left).Padding(FMargin(0.0f, 0.0f, 0.0f, 6.0f))
                                                [
                                                    MakePillBadge(
                                                        TAttribute<FText>::CreateLambda([this]()
                                                        {
                                                            const FSimMapItem* M = GM.IsValid() ? GM->FindMapById(GM->SelectedMapId) : nullptr;
                                                            return FText::FromString(M ? M->Category : TEXT("海岸竞速"));
                                                        }),
                                                        SteelBg, SteelText, 11.5f)
                                                ]
                                                + SVerticalBox::Slot().AutoHeight()
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        const FSimMapItem* M = GM.IsValid() ? GM->FindMapById(GM->SelectedMapId) : nullptr;
                                                        return FText::FromString(M ? M->Name : TEXT("沿海冲刺"));
                                                    })
                                                    .Font(FontBold(28.0f)).ColorAndOpacity(White)
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 3.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        const FSimMapItem* M = GM.IsValid() ? GM->FindMapById(GM->SelectedMapId) : nullptr;
                                                        return FText::FromString(M ? M->Theme : TEXT("午后晴海悬崖"));
                                                    })
                                                    .Font(FontBold(15.0f)).ColorAndOpacity(Amber)
                                                ]
                                            ]
                                        ]
                                    ]
                                    + SVerticalBox::Slot().FillHeight(0.44f).Padding(FMargin(22.0f, 16.0f))
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 12.0f))
                                        [
                                            SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonCard).Padding(FMargin(16.0f, 12.0f))
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight()
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("场景氛围与路况"))).Font(FontBold(13.0f)).ColorAndOpacity(Amber) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 5.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        const FSimMapItem* M = GM.IsValid() ? GM->FindMapById(GM->SelectedMapId) : nullptr;
                                                        return FText::FromString(M ? M->Subtitle : TEXT("经典午后晴海悬崖组合弯"));
                                                    })
                                                    .Font(FontRegular(14.5f)).ColorAndOpacity(White).AutoWrapText(true)
                                                ]
                                            ]
                                        ]
                                        + SVerticalBox::Slot().FillHeight(1.0f)[ SNew(SSpacer) ]
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().FillWidth(1.0f)
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight()
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("路线类型"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        const FSimMapItem* M = GM.IsValid() ? GM->FindMapById(GM->SelectedMapId) : nullptr;
                                                        return FText::FromString(FormatMapRouteKind(M));
                                                    })
                                                    .Font(FontBold(16.5f)).ColorAndOpacity(White)
                                                ]
                                            ]
                                            + SHorizontalBox::Slot().AutoWidth().HAlign(HAlign_Right)
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right)
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("路线长度"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right).Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        const FSimMapItem* M = GM.IsValid() ? GM->FindMapById(GM->SelectedMapId) : nullptr;
                                                        return FText::FromString(FormatMapLength(M));
                                                    })
                                                    .Font(FontDisplay(18.0f)).ColorAndOpacity(Amber)
                                                ]
                                            ]
                                        ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 12.0f, 0.0f, 0.0f))
                                        [
                                            SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonCard).Padding(FMargin(14.0f, 8.0f))
                                            [
                                                SNew(SHorizontalBox)
                                                + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        return FText::FromString(FString::Printf(TEXT("出游座驾：%s"), GM.IsValid() ? *GM->ActiveCarName : TEXT("GR86 Premium")));
                                                    })
                                                    .Font(FontRegular(13.0f)).ColorAndOpacity(Soft)
                                                ]
                                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        return FText::FromString(GM.IsValid()
                                                            ? FString::Printf(TEXT("%s %d"), *GM->ActiveCarPiLetter, GM->ActiveCarPiScore)
                                                            : TEXT("B 620"));
                                                    })
                                                    .Font(FontDisplay(13.5f)).ColorAndOpacity(SteelText)
                                                ]
                                            ]
                                        ]
                                    ]
                                ]
                            ]
                        ]
                    ]
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        MakeBottomFooter(
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 18.0f, 0.0f))
                            [
                                SNew(SBox).WidthOverride(134.0f)
                                [
                                    MakeAtelierButtonText(TEXT("‹  返回首页"), false, [this]()
                                    {
                                        if (GM.IsValid()) GM->NavigateTo(EAtelierScreen::Home);
                                        return FReply::Handled();
                                    }, TEXT(""), 48.0f)
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [
                                SNew(STextBlock)
                                .Text(FText::FromString(TEXT("方向键选择地图   ·   Enter 进入自由驾驶   ·   Esc 返回")))
                                .Font(FontRegular(13.0f)).ColorAndOpacity(DarkSub)
                            ],
                            SNew(SBox).WidthOverride(228.0f)
                            [
                                MakeAtelierButton(
                                    TAttribute<FText>::CreateLambda([this]()
                                    {
                                        if (GM.IsValid() && (GM->bLevelTransitioning || GM->bLaunchingRun))
                                        {
                                            return FText::FromString(TEXT("载入中…"));
                                        }
                                        return FText::FromString(TEXT("开始自由驾驶"));
                                    }),
                                    true,
                                    [this]()
                                    {
                                        if (GM.IsValid()) GM->StartFreeDriveOnMap(GM->SelectedMapId);
                                        return FReply::Handled();
                                    },
                                    TEXT("atelier/icon-steering.png"),
                                    50.0f,
                                    TAttribute<bool>::CreateLambda([this]() { return !GM.IsValid() || (!GM->bLaunchingRun && !GM->bLevelTransitioning); }))
                            ])
                    ]
                ];
        }

        // =========================================================================
        // Screen 2.6: 无限高速专属设置与出发页（EndlessHighway：选路 + 车流密度 + 模式）
        // =========================================================================
        TSharedRef<SWidget> BuildEndlessHighwayScreen()
        {
            auto MakeHighwayCard = [&](
                const FString& MapId,
                const TCHAR* Title,
                const TCHAR* ThemeTag,
                const TCHAR* Desc,
                const FString& ThumbRel,
                FLinearColor TagBg,
                FLinearColor TagFg) -> TSharedRef<SWidget>
            {
                const FSlateBrush* ThumbB = FCoastalAtelierAssets::Get().GetBrush(ThumbRel);
                if (!ThumbB) ThumbB = BrushOrWhite(TEXT("atelier/thumb-highway.png"));
                return SNew(SButton)
                    .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                    .IsFocusable(false)
                    .ContentPadding(FMargin(0.0f))
                    .OnClicked_Lambda([this, MapId]()
                    {
                        if (GM.IsValid() && GM->SelectedEndlessMapId != MapId)
                        {
                            GM->SelectedEndlessMapId = MapId;
                            GM->SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                            ++GM->StateRevision;
                        }
                        return FReply::Handled();
                    })
                    [
                        SNew(SBox).HeightOverride(96.0f)
                        [
                            SNew(SBorder)
                            .BorderImage_Lambda([this, MapId]() -> const FSlateBrush*
                            {
                                const bool bSel = GM.IsValid() && GM->SelectedEndlessMapId == MapId;
                                return bSel ? &Surfaces().CardActive : &Surfaces().CardIdle;
                            })
                            .Padding(FMargin(10.0f, 8.0f, 14.0f, 8.0f))
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 14.0f, 0.0f))
                                [
                                    SNew(SBox).WidthOverride(142.0f).HeightOverride(80.0f)
                                    [
                                        SNew(SImage).Image(ThumbB).ColorAndOpacity(White)
                                    ]
                                ]
                                + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                [
                                    SNew(SVerticalBox)
                                    + SVerticalBox::Slot().AutoHeight()
                                    [
                                        SNew(SHorizontalBox)
                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                        [
                                            SNew(STextBlock)
                                            .Text(FText::FromString(Title))
                                            .Font(FontBold(18.0f))
                                            .ColorAndOpacity_Lambda([this, MapId]() -> FSlateColor
                                            {
                                                return (GM.IsValid() && GM->SelectedEndlessMapId == MapId) ? Amber : White;
                                            })
                                        ]
                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(10.0f, 0.0f, 0.0f, 0.0f))
                                        [ MakePillBadge(FText::FromString(ThemeTag), TagBg, TagFg, 10.5f) ]
                                    ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                    [
                                        SNew(STextBlock)
                                        .Text(FText::FromString(Desc))
                                        .Font(FontRegular(12.5f)).ColorAndOpacity(Soft).AutoWrapText(true)
                                    ]
                                ]
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(10.0f, 0.0f, 0.0f, 0.0f))
                                [
                                    SNew(SBox).WidthOverride(22.0f).HeightOverride(22.0f)
                                    [
                                        SNew(SImage).Image_Lambda([this, MapId]() -> const FSlateBrush*
                                        {
                                            const bool bSel = GM.IsValid() && GM->SelectedEndlessMapId == MapId;
                                            return bSel ? &Surfaces().RadioActive : &Surfaces().RadioIdle;
                                        })
                                    ]
                                ]
                            ]
                        ]
                    ];
            };

            auto MakeDensityBtn = [&](const FString& Key, const TCHAR* Title, const TCHAR* Sub) -> TSharedRef<SWidget>
            {
                return SNew(SButton)
                    .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                    .IsFocusable(false)
                    .ContentPadding(FMargin(0.0f))
                    .OnClicked_Lambda([this, Key]()
                    {
                        if (GM.IsValid()) GM->SetTrafficDensityPreference(Key);
                        return FReply::Handled();
                    })
                    [
                        SNew(SBox).HeightOverride(70.0f)
                        [
                            SNew(SBorder)
                            .BorderImage_Lambda([this, Key]() -> const FSlateBrush*
                            {
                                const bool bSel = GM.IsValid() && GM->TrafficDensity == Key;
                                return bSel ? &Surfaces().CardActive : &Surfaces().CardIdle;
                            })
                            .HAlign(HAlign_Center).VAlign(VAlign_Center)
                            .Padding(FMargin(10.0f, 8.0f))
                            [
                                SNew(SVerticalBox)
                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Center)
                                [
                                    SNew(STextBlock)
                                    .Text(FText::FromString(Title))
                                    .Font(FontBold(16.0f))
                                    .ColorAndOpacity_Lambda([this, Key]() -> FSlateColor
                                    {
                                        return (GM.IsValid() && GM->TrafficDensity == Key) ? Amber : White;
                                    })
                                ]
                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Center).Padding(FMargin(0.0f, 3.0f, 0.0f, 0.0f))
                                [ SNew(STextBlock).Text(FText::FromString(Sub)).Font(FontRegular(13.0f)).ColorAndOpacity(DarkSub) ]
                            ]
                        ]
                    ];
            };

            auto MakeModeBtn = [&](bool bChallenge, const TCHAR* Title, const TCHAR* Sub) -> TSharedRef<SWidget>
            {
                return SNew(SButton)
                    .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                    .IsFocusable(false)
                    .ContentPadding(FMargin(0.0f))
                    .OnClicked_Lambda([this, bChallenge]()
                    {
                        if (GM.IsValid() && GM->bEndlessChallenge != bChallenge)
                        {
                            GM->bEndlessChallenge = bChallenge;
                            GM->SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                            ++GM->StateRevision;
                        }
                        return FReply::Handled();
                    })
                    [
                        SNew(SBox).HeightOverride(76.0f)
                        [
                            SNew(SBorder)
                            .BorderImage_Lambda([this, bChallenge]() -> const FSlateBrush*
                            {
                                const bool bSel = GM.IsValid() && GM->bEndlessChallenge == bChallenge;
                                return bSel ? &Surfaces().CardActive : &Surfaces().CardIdle;
                            })
                            .Padding(FMargin(16.0f, 10.0f))
                            .VAlign(VAlign_Center)
                            [
                                SNew(SVerticalBox)
                                + SVerticalBox::Slot().AutoHeight()
                                [
                                    SNew(STextBlock)
                                    .Text(FText::FromString(Title))
                                    .Font(FontBold(16.5f))
                                    .ColorAndOpacity_Lambda([this, bChallenge]() -> FSlateColor
                                    {
                                        return (GM.IsValid() && GM->bEndlessChallenge == bChallenge) ? Amber : White;
                                    })
                                ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                [ SNew(STextBlock).Text(FText::FromString(Sub)).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                            ]
                        ]
                    ];
            };

            return SNew(SBorder)
                .Visibility_Lambda([this]()
                {
                    return (GM.IsValid() && GM->RacePhaseCode == 0 && GM->CurrentScreen == EAtelierScreen::EndlessHighway)
                        ? EVisibility::Visible : EVisibility::Collapsed;
                })
                .BorderImage(WhiteBox())
                .BorderBackgroundColor(Backdrop)
                .Padding(FMargin(0.0f))
                [
                    SNew(SVerticalBox)
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        MakeSubPageTopBar(TEXT("无限高速 · 车流巡航"),
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 12.0f, 0.0f))
                            [
                                MakePillBadge(
                                    TAttribute<FText>::CreateLambda([this]()
                                    {
                                        return FText::FromString(FString::Printf(TEXT("座驾：%s  ·  %s %d"),
                                            GM.IsValid() ? *GM->ActiveCarName : TEXT("GR86 Premium"),
                                            GM.IsValid() ? *GM->ActiveCarPiLetter : TEXT("B"),
                                            GM.IsValid() ? GM->ActiveCarPiScore : 620));
                                    }),
                                    Obsidian, Amber, 13.0f)
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [
                                SNew(SBox).WidthOverride(132.0f)
                                [
                                    MakeAtelierButtonText(TEXT("海岸车库"), false, [this]()
                                    {
                                        if (GM.IsValid()) GM->OpenGarageFrom(EAtelierScreen::EndlessHighway);
                                        return FReply::Handled();
                                    }, TEXT(""), 40.0f)
                                ]
                            ])
                    ]
                    + SVerticalBox::Slot().FillHeight(1.0f).Padding(FMargin(32.0f, 18.0f, 32.0f, 16.0f))
                    [
                        SNew(SHorizontalBox)
                        // 左侧 56%：选路 + 车流密度 + 巡航/挑战模式
                        + SHorizontalBox::Slot().FillWidth(0.56f).Padding(FMargin(0.0f, 0.0f, 22.0f, 0.0f))
                        [
                            SNew(SVerticalBox)
                            + SVerticalBox::Slot().AutoHeight()
                            [ SNew(STextBlock).Text(FText::FromString(TEXT("01  /  高速路段"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 6.0f, 0.0f, 8.0f))
                            [
                                MakeHighwayCard(
                                    TEXT("four-seasons"),
                                    TEXT("四季山海长廊"),
                                    TEXT("高级动态 · 四季风云"),
                                    TEXT("春夏秋冬自然融洽切换 · 飘零落叶 · 烈日夕阳 · 电闪雷鸣倾盆大雨。"),
                                    TEXT("maps/four-seasons.png"),
                                    FLinearColor::FromSRGBColor(FColor(42, 34, 62, 245)),
                                    FLinearColor::FromSRGBColor(FColor(255, 198, 224, 255)))
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 8.0f))
                            [
                                MakeHighwayCard(
                                    TEXT("expressway-morning"),
                                    TEXT("晴晨滨海直道"),
                                    TEXT("晴晨蔚蓝 · 三车道直道"),
                                    TEXT("开阔三车道滨海高速，视野通透、车流穿梭畅快淋漓。"),
                                    TEXT("maps/expressway-morning.png"),
                                    SteelBg, SteelText)
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 12.0f))
                            [
                                MakeHighwayCard(
                                    TEXT("expressway-amber"),
                                    TEXT("暮金红岩弯坡"),
                                    TEXT("暮金暖阳 · 连续起伏弯坡"),
                                    TEXT("红岩斜阳下的连续起伏弯坡高速，考验高速入弯节奏。"),
                                    TEXT("maps/expressway-amber.png"),
                                    AmberWash, Amber)
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 8.0f))
                            [ SNew(STextBlock).Text(FText::FromString(TEXT("02  /  车流密度"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 16.0f))
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(0.0f, 0.0f, 8.0f, 0.0f))
                                [ MakeDensityBtn(TEXT("light"), TEXT("稀疏 (6 车)"), TEXT("从容超车 · 轻松巡航")) ]
                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(4.0f, 0.0f, 4.0f, 0.0f))
                                [ MakeDensityBtn(TEXT("normal"), TEXT("常规 (12 车)"), TEXT("真实高速车流节奏")) ]
                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(8.0f, 0.0f, 0.0f, 0.0f))
                                [ MakeDensityBtn(TEXT("busy"), TEXT("繁忙 (18 车)"), TEXT("高密穿梭 · 极限变道")) ]
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 8.0f))
                            [ SNew(STextBlock).Text(FText::FromString(TEXT("03  /  行驶模式"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                            + SVerticalBox::Slot().AutoHeight()
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(0.0f, 0.0f, 8.0f, 0.0f))
                                [ MakeModeBtn(false, TEXT("无限自由巡航"), TEXT("无终点限制 · 自由穿梭车流")) ]
                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(8.0f, 0.0f, 0.0f, 0.0f))
                                [ MakeModeBtn(true, TEXT("5 公里无碰撞挑战"), TEXT("0 碰撞冲刺 5.00 km 计时纪录")) ]
                            ]
                        ]
                        // 右侧 44%：选中高速实景大图与出发配置总览
                        + SHorizontalBox::Slot().FillWidth(0.44f)
                        [
                            SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge).Padding(FMargin(1.0f))
                            [
                                SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(ObsidianDeep)
                                [
                                    SNew(SVerticalBox)
                                    + SVerticalBox::Slot().FillHeight(0.56f)
                                    [
                                        SNew(SOverlay)
                                        + SOverlay::Slot()[ SAssignNew(EndlessPreviewPhotoHost, SBox) ]
                                        + SOverlay::Slot().VAlign(VAlign_Bottom)
                                        [
                                            SNew(SBorder)
                                            .BorderImage(WhiteBox())
                                            .BorderBackgroundColor(FLinearColor(0.007f, 0.010f, 0.018f, 0.86f))
                                            .Padding(FMargin(22.0f, 14.0f))
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Left).Padding(FMargin(0.0f, 0.0f, 0.0f, 6.0f))
                                                [
                                                    MakePillBadge(FText::FromString(TEXT("无限高速 · 车流巡航")), Amber, Ink, 11.5f)
                                                ]
                                                + SVerticalBox::Slot().AutoHeight()
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        const FSimMapItem* M = GM.IsValid() ? GM->FindMapById(GM->SelectedEndlessMapId) : nullptr;
                                                        return FText::FromString(M ? M->Name : TEXT("四季山海长廊"));
                                                    })
                                                    .Font(FontBold(28.0f)).ColorAndOpacity(White)
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 3.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        const FSimMapItem* M = GM.IsValid() ? GM->FindMapById(GM->SelectedEndlessMapId) : nullptr;
                                                        return FText::FromString(M ? M->Theme : TEXT("四季流转 · 风云山海"));
                                                    })
                                                    .Font(FontBold(14.5f)).ColorAndOpacity(Amber)
                                                ]
                                            ]
                                        ]
                                    ]
                                    + SVerticalBox::Slot().FillHeight(0.44f).Padding(FMargin(22.0f, 16.0f))
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 12.0f))
                                        [
                                            SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonCard).Padding(FMargin(16.0f, 12.0f))
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight()
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("高速巡航要领"))).Font(FontBold(13.0f)).ColorAndOpacity(Amber) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 5.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        if (GM.IsValid() && GM->SelectedEndlessMapId == TEXT("four-seasons"))
                                                        {
                                                            return FText::FromString(TEXT("四季景致随里程自然更迭，暴雨与冬雪时路面附着下降请提前制动；驾驶期按 K 可随时切换下一天时。"));
                                                        }
                                                        return FText::FromString(TEXT("留意前方车流变道与速度差，合理预留超车空间。行驶中随时可按 Esc 暂停或切换路段。"));
                                                    })
                                                    .Font(FontRegular(14.0f)).ColorAndOpacity(White).AutoWrapText(true)
                                                ]
                                            ]
                                        ]
                                        + SVerticalBox::Slot().FillHeight(1.0f)[ SNew(SSpacer) ]
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().FillWidth(1.0f)
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight()
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("当前车流密度"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        return FText::FromString(FormatTrafficDensityLabel(GM.IsValid() ? GM->TrafficDensity : TEXT("normal")));
                                                    })
                                                    .Font(FontBold(17.0f)).ColorAndOpacity(White)
                                                ]
                                            ]
                                            + SHorizontalBox::Slot().AutoWidth().HAlign(HAlign_Right)
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right)
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("已选模式"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right).Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        return FText::FromString((GM.IsValid() && GM->bEndlessChallenge) ? TEXT("5 公里无碰撞挑战") : TEXT("无限自由巡航"));
                                                    })
                                                    .Font(FontBold(17.0f)).ColorAndOpacity(Amber)
                                                ]
                                            ]
                                        ]
                                    ]
                                ]
                            ]
                        ]
                    ]
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        MakeBottomFooter(
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 18.0f, 0.0f))
                            [
                                SNew(SBox).WidthOverride(134.0f)
                                [
                                    MakeAtelierButtonText(TEXT("‹  返回首页"), false, [this]()
                                    {
                                        if (GM.IsValid()) GM->NavigateTo(EAtelierScreen::Home);
                                        return FReply::Handled();
                                    }, TEXT(""), 48.0f)
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [
                                SNew(STextBlock)
                                .Text(FText::FromString(TEXT("W/S 选高速路段   ·   A/D 调车流密度   ·   Tab 切模式   ·   Enter 立即驶入")))
                                .Font(FontRegular(13.0f)).ColorAndOpacity(DarkSub)
                            ],
                            SNew(SBox).WidthOverride(248.0f)
                            [
                                MakeAtelierButton(
                                    TAttribute<FText>::CreateLambda([this]()
                                    {
                                        if (GM.IsValid() && (GM->bLevelTransitioning || GM->bLaunchingRun))
                                        {
                                            return FText::FromString(TEXT("载入中…"));
                                        }
                                        return FText::FromString(TEXT("驶入无限高速"));
                                    }),
                                    true,
                                    [this]()
                                    {
                                        if (GM.IsValid())
                                        {
                                            GM->StartEndlessHighway(GM->SelectedEndlessMapId, GM->TrafficDensity, GM->bEndlessChallenge);
                                        }
                                        return FReply::Handled();
                                    },
                                    TEXT("atelier/icon-steering.png"),
                                    52.0f,
                                    TAttribute<bool>::CreateLambda([this]() { return !GM.IsValid() || (!GM->bLaunchingRun && !GM->bLevelTransitioning); }))
                            ])
                    ]
                ];
        }

        // =========================================================================
        // Screen 3: 海岸车库（Garage：返回来源页记忆 + 零开发文案）
        // =========================================================================
        TSharedRef<SWidget> BuildGarageScreen()
        {

            auto MakeGarageTab = [&](const TCHAR* Title, int32 TabIdx) -> TSharedRef<SWidget>
            {
                return SNew(SButton)
                    .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                    .IsFocusable(false)
                    .ContentPadding(FMargin(14.0f, 10.0f))
                    .OnClicked_Lambda([this, TabIdx]()
                    {
                        if (GM.IsValid() && GM->GarageSubTab != TabIdx)
                        {
                            GM->GarageSubTab = TabIdx;
                            CachedGarageSubTab = TabIdx;
                            if (GarageScrollBox.IsValid())
                            {
                                GarageScrollBox->ScrollToStart();
                            }
                            GM->SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                        }
                        return FReply::Handled();
                    })
                    [
                        SNew(SVerticalBox)
                        + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Center)
                        [
                            SNew(STextBlock)
                            .Text(FText::FromString(Title))
                            .Font(FontBold(16.0f))
                            .ColorAndOpacity_Lambda([this, TabIdx]() -> FSlateColor
                            {
                                return (GM.IsValid() && GM->GarageSubTab == TabIdx) ? White : Soft;
                            })
                        ]
                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 7.0f, 0.0f, 0.0f))
                        [
                            SNew(SBox).HeightOverride(3.0f)
                            [
                                SNew(SBorder)
                                .BorderImage(WhiteBox())
                                .BorderBackgroundColor_Lambda([this, TabIdx]() -> FSlateColor
                                {
                                    return (GM.IsValid() && GM->GarageSubTab == TabIdx) ? Amber : FLinearColor(0, 0, 0, 0);
                                })
                            ]
                        ]
                    ];
            };

            return SNew(SVerticalBox)
                .Visibility_Lambda([this]()
                {
                    return (GM.IsValid() && GM->RacePhaseCode == 0 && GM->CurrentScreen == EAtelierScreen::Garage)
                        ? EVisibility::Visible : EVisibility::Collapsed;
                })
                + SVerticalBox::Slot().FillHeight(1.0f)
                [
                    SNew(SHorizontalBox)
                    + SHorizontalBox::Slot().FillWidth(1.0f)
                    [
                        SNew(SOverlay)
                        + SOverlay::Slot()
                        [
                            SNew(SGarageOrbitCanvas).GameMode(GM)
                        ]
                        + SOverlay::Slot().HAlign(HAlign_Fill).VAlign(VAlign_Top)
                        [
                            MakeShowroomTopBar(FText::FromString(TEXT("海岸车库")),
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().AutoWidth()[ MakeGarageTab(TEXT("我的车辆"), 0) ]
                                + SHorizontalBox::Slot().AutoWidth()[ MakeGarageTab(TEXT("车身颜色"), 1) ]
                                + SHorizontalBox::Slot().AutoWidth()[ MakeGarageTab(TEXT("改装套件"), 2) ]
                                + SHorizontalBox::Slot().AutoWidth()[ MakeGarageTab(TEXT("专业调校"), 3) ])
                        ]
                        + SOverlay::Slot().HAlign(HAlign_Left).VAlign(VAlign_Top).Padding(FMargin(24.0f, 118.0f, 0.0f, 0.0f))
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(0.0f, 0.0f, 8.0f, 0.0f))
                            [
                                SNew(SBox).WidthOverride(152.0f)
                                [
                                    MakeAtelierButtonText(TEXT("↺  重置视角"), false, [this]()
                                    {
                                        if (GM.IsValid()) GM->ResetGarageCamera();
                                        return FReply::Handled();
                                    }, TEXT(""), 40.0f)
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth()
                            [
                                SNew(SBox).WidthOverride(152.0f)
                                [
                                    MakeAtelierButton(
                                        FText::FromString(TEXT("重载工程车")), false, [this]()
                                        {
                                            if (GM.IsValid()) GM->SendSimpleCommand(TEXT("reload_workspace_vehicle"));
                                            return FReply::Handled();
                                        }, TEXT(""), 40.0f,
                                        TAttribute<bool>::CreateLambda([this]()
                                        {
                                            return GM.IsValid() && !GM->bLaunchingRun && !GM->bLevelTransitioning;
                                        }))
                                ]
                            ]
                        ]
                        + SOverlay::Slot().HAlign(HAlign_Left).VAlign(VAlign_Bottom).Padding(FMargin(24.0f, 0.0f, 0.0f, 18.0f))
                        [
                            SNew(SBox).WidthOverride(760.0f).HeightOverride(126.0f)
                            [
                                SNew(SBorder)
                                .BorderImage(&Surfaces().VehicleStrip)
                                .Padding(FMargin(20.0f, 12.0f, 16.0f, 12.0f))
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().FillWidth(0.48f).VAlign(VAlign_Center)
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("当前座驾"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(8.0f, 0.0f, 0.0f, 0.0f))
                                            [
                                                MakePillBadge(
                                                    TAttribute<FText>::CreateLambda([this]()
                                                    {
                                                        return FText::FromString(GM.IsValid()
                                                            ? FString::Printf(TEXT("%s %d"), *GM->ActiveCarPiLetter, GM->ActiveCarPiScore)
                                                            : TEXT("B 620"));
                                                    }),
                                                    SteelBg, SteelText, 12.0f, true)
                                            ]
                                        ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 2.0f))
                                        [
                                            SNew(STextBlock)
                                            .Text_Lambda([this]() { return FText::FromString(GM.IsValid() ? GM->ActiveCarName : TEXT("GR86 Premium")); })
                                            .Font(FontBold(18.5f)).ColorAndOpacity(White)
                                        ]
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(STextBlock)
                                            .Text_Lambda([this]()
                                            {
                                                if (!GM.IsValid()) return FText::GetEmpty();
                                                return FText::FromString(FString::Printf(TEXT("%s  ·  %s"), *GM->ActiveCarDrive, *GM->ActivePaintName));
                                            })
                                            .Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub)
                                        ]
                                    ]
                                    + SHorizontalBox::Slot().FillWidth(0.52f).VAlign(VAlign_Center).Padding(FMargin(14.0f, 0.0f, 12.0f, 0.0f))
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 4.0f))
                                        [ MakeStatBar(TEXT("动力"), [this]() { return GM.IsValid() ? GM->StatPower : 0.6f; }, [this]() { return FString::Printf(TEXT("%d kW"), GM.IsValid() ? GM->ActiveCarPowerKw : 170); }) ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 4.0f))
                                        [ MakeStatBar(TEXT("推重"), [this]() { return GM.IsValid() ? GM->StatPw : 0.6f; }, [this]() { return FString::Printf(TEXT("%.0f W/kg"), GM.IsValid() ? (double(GM->ActiveCarPowerKw) / FMath::Max(500.0, double(GM->ActiveCarMassKg)) * 1000.0) : 133.0); }) ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 4.0f))
                                        [ MakeStatBar(TEXT("轻量"), [this]() { return GM.IsValid() ? GM->StatLight : 0.55f; }, [this]() { return FString::Printf(TEXT("%d kg"), GM.IsValid() ? GM->ActiveCarMassKg : 1275); }) ]
                                        + SVerticalBox::Slot().AutoHeight()
                                        [ MakeStatBar(TEXT("制动"), [this]() { return GM.IsValid() ? GM->StatBrake : 0.65f; }, [this]() { return FString::Printf(TEXT("%d Nm"), GM.IsValid() ? GM->BrakeTorqueNm : 3200); }) ]
                                    ]
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                    [ SAssignNew(GarageMiniCarHost, SBox).WidthOverride(132.0f).HeightOverride(76.0f) ]
                                ]
                            ]
                        ]
                    ]

                    + SHorizontalBox::Slot().AutoWidth()
                    [
                        SNew(SBox).WidthOverride(468.0f)
                        [
                            SNew(SBorder)
                            .BorderImage(&Surfaces().Dock)
                            .Padding(FMargin(32.0f, 18.0f, 28.0f, 18.0f))
                            [
                                SNew(SVerticalBox)
                                + SVerticalBox::Slot().AutoHeight()
                                [
                                    SNew(SVerticalBox)
                                    .Visibility_Lambda([this]()
                                    {
                                        const bool bHasBottomReturn = GM.IsValid() && (GM->GarageReturnScreen == EAtelierScreen::CareerBrief
                                            || GM->GarageReturnScreen == EAtelierScreen::EndlessHighway);
                                        return bHasBottomReturn ? EVisibility::Collapsed : EVisibility::Visible;
                                    })
                                    + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right)
                                    [
                                        SNew(SBox).WidthOverride(154.0f)
                                        [
                                            MakeAtelierButton(
                                                TAttribute<FText>::CreateLambda([this]()
                                                {
                                                    return FText::FromString(GM.IsValid() ? GM->GarageReturnLabel() : TEXT("‹  返回首页"));
                                                }),
                                                false,
                                                [this]()
                                                {
                                                    if (GM.IsValid()) GM->NavigateBack();
                                                    return FReply::Handled();
                                                },
                                                TEXT(""),
                                                42.0f)
                                        ]
                                    ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 14.0f, 0.0f, 14.0f))
                                    [ SNew(SBox).HeightOverride(1.0f)[ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge) ] ]
                                ]
                                + SVerticalBox::Slot().FillHeight(1.0f)
                                [
                                    SAssignNew(GarageScrollBox, SScrollBox)
                                    + SScrollBox::Slot()
                                    [
                                        SNew(SVerticalBox)
                                        .Visibility_Lambda([this]() { return (GM.IsValid() && GM->GarageSubTab == 0) ? EVisibility::Visible : EVisibility::Collapsed; })
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 10.0f))
                                        [ SNew(STextBlock).Text(FText::FromString(TEXT("选择车辆"))).Font(FontBold(22.0f)).ColorAndOpacity(White) ]
                                        + SVerticalBox::Slot().AutoHeight()[ SAssignNew(GarageCarsBox, SVerticalBox) ]
                                    ]
                                    + SScrollBox::Slot()
                                    [
                                        SNew(SVerticalBox)
                                        .Visibility_Lambda([this]() { return (GM.IsValid() && GM->GarageSubTab == 1) ? EVisibility::Visible : EVisibility::Collapsed; })
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 10.0f))
                                        [ SNew(STextBlock).Text(FText::FromString(TEXT("车身涂装"))).Font(FontBold(22.0f)).ColorAndOpacity(White) ]
                                        + SVerticalBox::Slot().AutoHeight()[ SAssignNew(GaragePaintsBox, SVerticalBox) ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 10.0f, 0.0f, 0.0f))
                                        [
                                            MakeAtelierButtonText(TEXT("恢复原厂车漆"), false, [this]()
                                            {
                                                if (GM.IsValid()) GM->SendSimpleCommand(TEXT("reset_paint"));
                                                return FReply::Handled();
                                            }, TEXT("atelier/icon-paint.png"), 46.0f)
                                        ]
                                    ]
                                    + SScrollBox::Slot()
                                    [
                                        SNew(SVerticalBox)
                                        .Visibility_Lambda([this]() { return (GM.IsValid() && GM->GarageSubTab == 2) ? EVisibility::Visible : EVisibility::Collapsed; })
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 10.0f))
                                        [ SNew(STextBlock).Text(FText::FromString(TEXT("底盘与动力套件"))).Font(FontBold(22.0f)).ColorAndOpacity(White) ]
                                        + SVerticalBox::Slot().AutoHeight()[ SAssignNew(GaragePartsBox, SVerticalBox) ]
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(SVerticalBox)
                                            .Visibility_Lambda([this]() { return (GM.IsValid() && (GM->bCanRestoreStock || GM->bVehicleModified)) ? EVisibility::Visible : EVisibility::Collapsed; })
                                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 10.0f, 0.0f, 0.0f))
                                            [
                                                SNew(SHorizontalBox)
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(0.0f, 0.0f, 6.0f, 0.0f))
                                                [
                                                    MakeAtelierButton(
                                                        FText::FromString(TEXT("撤销上步")),
                                                        false,
                                                        [this]()
                                                        {
                                                            if (GM.IsValid()) GM->SendSimpleCommand(TEXT("restore_stock"));
                                                            return FReply::Handled();
                                                        },
                                                        TEXT(""),
                                                        44.0f,
                                                        TAttribute<bool>::CreateLambda([this]() { return GM.IsValid() && GM->bCanRestoreStock; }))
                                                ]
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(6.0f, 0.0f, 0.0f, 0.0f))
                                                [
                                                    MakeAtelierButton(
                                                        FText::FromString(TEXT("恢复原厂")),
                                                        false,
                                                        [this]()
                                                        {
                                                            if (GM.IsValid()) GM->SendSimpleCommand(TEXT("reset_factory"));
                                                            return FReply::Handled();
                                                        },
                                                        TEXT(""),
                                                        44.0f,
                                                        TAttribute<bool>::CreateLambda([this]() { return GM.IsValid() && GM->bVehicleModified; }))
                                                ]
                                            ]
                                        ]
                                    ]
                                    + SScrollBox::Slot()
                                    [
                                        SNew(SVerticalBox)
                                        .Visibility_Lambda([this]() { return (GM.IsValid() && GM->GarageSubTab == 3) ? EVisibility::Visible : EVisibility::Collapsed; })
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 10.0f))
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("专业改装调校"))).Font(FontBold(22.0f)).ColorAndOpacity(White) ]
                                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                            [
                                                MakePillBadge(
                                                    TAttribute<FText>::CreateLambda([this]()
                                                    {
                                                        return FText::FromString((GM.IsValid() && GM->bVehicleModified) ? TEXT("已调校") : TEXT("原厂设定"));
                                                    }),
                                                    SteelBg, Amber, 11.5f)
                                            ]
                                        ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 10.0f))
                                        [ SAssignNew(GarageSetupGroupsBox, SVerticalBox) ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 10.0f))
                                        [
                                            SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonCard).Padding(FMargin(12.0f, 8.0f))
                                            [
                                                SNew(STextBlock)
                                                .Text_Lambda([this]()
                                                {
                                                    if (!GM.IsValid()) return FText::GetEmpty();
                                                    if (const FSimSetupGroup* G = GM->FindSetupGroup(GM->SelectedSetupGroup))
                                                    {
                                                        return FText::FromString(G->Help);
                                                    }
                                                    return FText::FromString(TEXT("精细调整车辆动力、轮胎、制动与悬架参数，实时改变驾驶手感。"));
                                                })
                                                .Font(FontRegular(13.5f)).ColorAndOpacity(Soft).AutoWrapText(true)
                                            ]
                                        ]
                                        + SVerticalBox::Slot().AutoHeight()[ SAssignNew(GarageSetupFieldsBox, SVerticalBox) ]
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(SVerticalBox)
                                            .Visibility_Lambda([this]() { return (GM.IsValid() && (GM->bCanRestoreStock || GM->bVehicleModified)) ? EVisibility::Visible : EVisibility::Collapsed; })
                                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 8.0f, 0.0f, 12.0f))
                                            [
                                                SNew(SHorizontalBox)
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(0.0f, 0.0f, 6.0f, 0.0f))
                                                [
                                                    MakeAtelierButton(
                                                        FText::FromString(TEXT("撤销上步")),
                                                        false,
                                                        [this]()
                                                        {
                                                            if (GM.IsValid()) GM->SendSimpleCommand(TEXT("restore_stock"));
                                                            return FReply::Handled();
                                                        },
                                                        TEXT(""),
                                                        42.0f,
                                                        TAttribute<bool>::CreateLambda([this]() { return GM.IsValid() && GM->bCanRestoreStock; }))
                                                ]
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(6.0f, 0.0f, 0.0f, 0.0f))
                                                [
                                                    MakeAtelierButton(
                                                        FText::FromString(TEXT("恢复原厂")),
                                                        false,
                                                        [this]()
                                                        {
                                                            if (GM.IsValid()) GM->SendSimpleCommand(TEXT("reset_factory"));
                                                            return FReply::Handled();
                                                        },
                                                        TEXT(""),
                                                        42.0f,
                                                        TAttribute<bool>::CreateLambda([this]() { return GM.IsValid() && GM->bVehicleModified; }))
                                                ]
                                            ]
                                        ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 8.0f))
                                        [ SNew(STextBlock).Text(FText::FromString(TEXT("实时底盘总览"))).Font(FontBold(15.5f)).ColorAndOpacity(Soft) ]
                                        + SVerticalBox::Slot().AutoHeight()[ SAssignNew(GarageSpecsBox, SVerticalBox) ]
                                    ]
                                ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 12.0f, 0.0f, 0.0f))
                                [
                                    MakeAtelierButton(
                                        TAttribute<FText>::CreateLambda([this]()
                                        {
                                            if (GM.IsValid() && (GM->bLaunchingRun || GM->bLevelTransitioning)) return FText::FromString(TEXT("载入中…"));
                                            if (GM.IsValid() && GM->GarageReturnScreen == EAtelierScreen::CareerBrief)
                                            {
                                                return FText::FromString(TEXT("确认车辆并返回简报"));
                                            }
                                            if (GM.IsValid() && GM->GarageReturnScreen == EAtelierScreen::EndlessHighway)
                                            {
                                                return FText::FromString(TEXT("确认车辆并返回高速"));
                                            }
                                            return FText::FromString(TEXT("驾驶此车试跑"));
                                        }),
                                        true,
                                        [this]()
                                        {
                                            if (!GM.IsValid()) return FReply::Handled();
                                            if (GM->GarageReturnScreen == EAtelierScreen::CareerBrief
                                                || GM->GarageReturnScreen == EAtelierScreen::EndlessHighway)
                                            {
                                                GM->NavigateBack();
                                            }
                                            else if (GM->GarageReturnScreen == EAtelierScreen::MapSelect)
                                            {
                                                GM->StartFreeDriveOnMap(GM->SelectedMapId);
                                            }
                                            else
                                            {
                                                GM->StartRunSafe(TEXT("start_free_drive"));
                                            }
                                            return FReply::Handled();
                                        },
                                        TEXT("atelier/icon-steering.png"),
                                        54.0f,
                                        TAttribute<bool>::CreateLambda([this]() { return !GM.IsValid() || (!GM->bLaunchingRun && !GM->bLevelTransitioning); }))
                                ]
                            ]
                        ]
                    ]
                ]
                + SVerticalBox::Slot().AutoHeight()
                [
                    MakeBottomFooter(
                        SNew(STextBlock)
                        .Text_Lambda([this]()
                        {
                            if (GM.IsValid() && !GM->StatusNotice.IsEmpty()) return FText::FromString(GM->StatusNotice);
                            return FText::FromString(TEXT("拖拽画面 / 按住 ← → 连续旋转   ·   滚轮缩放   ·   双击重置   ·   Q / E 切页   ·   Esc 返回"));
                        })
                        .Font(FontRegular(13.0f)).ColorAndOpacity(DarkSub),
                        SNew(STextBlock)
                        .Text_Lambda([this]() { return FText::FromString(FString::Printf(TEXT("★ %d / 18 星"), GM.IsValid() ? GM->TotalCareerStars : 0)); })
                        .Font(FontBold(14.5f)).ColorAndOpacity(Amber))
                ];
        }

        // =========================================================================
        // Screen 4: 三栏系统设置中心（Settings：双向 ‹ / › 调节 + 零技术废话）
        // =========================================================================
        TSharedRef<SWidget> BuildSettingsScreen()
        {
            struct FCatSpec { const TCHAR* Title; const TCHAR* Sub; const TCHAR* Icon; };
            const FCatSpec Cats[4] = {
                { TEXT("画面设置"), TEXT("显示 · 画质 · 帧率"), TEXT("atelier/icon-compass.png") },
                { TEXT("声音设置"), TEXT("混音 · 电台 · 静音"), TEXT("atelier/icon-speaker.png") },
                { TEXT("驾驶辅助"), TEXT("模式 · ABS · TCS · ESC"), TEXT("atelier/icon-steering.png") },
                { TEXT("镜头与界面"), TEXT("默认视角 · 视野 · 单位"), TEXT("atelier/icon-sliders.png") },
            };

            TSharedRef<SVerticalBox> CatBox = SNew(SVerticalBox);
            for (int32 i = 0; i < 4; ++i)
            {
                CatBox->AddSlot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 10.0f))
                [
                    SNew(SButton)
                    .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                    .IsFocusable(false)
                    .ContentPadding(FMargin(0.0f))
                    .OnClicked_Lambda([this, i]()
                    {
                        if (GM.IsValid())
                        {
                            GM->SettingsCategory = i;
                            GM->ResetSettingsDetailForCategory();
                            GM->SendJsonCommand(FString::Printf(TEXT("{\"op\":\"set_music_preview\",\"enabled\":%s}"), i == 1 ? TEXT("true") : TEXT("false")));
                            GM->SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                            ++GM->StateRevision;
                        }
                        return FReply::Handled();
                    })
                    [
                        SNew(SBox).HeightOverride(76.0f)
                        [
                            SNew(SBorder)
                            .BorderImage_Lambda([this, i]() -> const FSlateBrush*
                            {
                                return (GM.IsValid() && GM->SettingsCategory == i) ? &Surfaces().CardActive : &Surfaces().CardIdle;
                            })
                            .Padding(FMargin(16.0f, 12.0f))
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 14.0f, 0.0f))
                                [ MakeIcon(Cats[i].Icon, 24.0f, 24.0f, Soft) ]
                                + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                [
                                    SNew(SVerticalBox)
                                    + SVerticalBox::Slot().AutoHeight()
                                    [
                                        SNew(STextBlock)
                                        .Text(FText::FromString(Cats[i].Title))
                                        .Font(FontBold(16.5f))
                                        .ColorAndOpacity_Lambda([this, i]() -> FSlateColor
                                        {
                                            return (GM.IsValid() && GM->SettingsCategory == i) ? Amber : White;
                                        })
                                    ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 3.0f, 0.0f, 0.0f))
                                    [ SNew(STextBlock).Text(FText::FromString(Cats[i].Sub)).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                ]
                            ]
                        ]
                    ]
                ];
            }

            return SNew(SBorder)
                .Visibility_Lambda([this]()
                {
                    if (!GM.IsValid()) return EVisibility::Collapsed;
                    const bool bShow = (GM->CurrentScreen == EAtelierScreen::Settings)
                        && (GM->RacePhaseCode == 0 || (GM->RacePhaseCode == 3 && GM->bSettingsFromPause));
                    return bShow ? EVisibility::Visible : EVisibility::Collapsed;
                })
                .BorderImage(WhiteBox())
                .BorderBackgroundColor(Backdrop)
                [
                    SNew(SVerticalBox)
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        MakeSubPageTopBar(TEXT("系统设置"),
                            SNew(SBox).WidthOverride(134.0f)
                            [
                                MakeAtelierButtonText(TEXT("‹  返回"), false, [this]()
                                {
                                    if (GM.IsValid()) GM->NavigateBack();
                                    return FReply::Handled();
                                }, TEXT(""), 42.0f)
                            ])
                    ]
                    + SVerticalBox::Slot().FillHeight(1.0f).Padding(FMargin(32.0f, 18.0f, 32.0f, 16.0f))
                    [
                        SNew(SHorizontalBox)
                        + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(0.0f, 0.0f, 20.0f, 0.0f))
                        [ SNew(SBox).WidthOverride(288.0f)[ CatBox ] ]
                        + SHorizontalBox::Slot().FillWidth(0.62f).Padding(FMargin(0.0f, 0.0f, 20.0f, 0.0f))
                        [
                            SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge).Padding(FMargin(1.0f))
                            [
                                SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(ObsidianDeep).Padding(FMargin(20.0f, 16.0f))
                                [
                                    SNew(SScrollBox)
                                    + SScrollBox::Slot()[ SAssignNew(SettingsRowsBox, SVerticalBox) ]
                                ]
                            ]
                        ]
                        + SHorizontalBox::Slot().FillWidth(0.38f)
                        [
                            SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge).Padding(FMargin(1.0f))
                            [
                                SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(ObsidianDeep).Padding(FMargin(24.0f, 22.0f))
                                [
                                    SNew(SVerticalBox)
                                    + SVerticalBox::Slot().AutoHeight()
                                    [
                                        SNew(SHorizontalBox)
                                        + SHorizontalBox::Slot().AutoWidth()
                                        [ SNew(SBox).WidthOverride(4.0f).HeightOverride(24.0f)[ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(Amber) ] ]
                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(10.0f, 0.0f, 0.0f, 0.0f))
                                        [ SNew(STextBlock).Text(FText::FromString(TEXT("说明"))).Font(FontBold(14.5f)).ColorAndOpacity(Amber) ]
                                    ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 16.0f, 0.0f, 8.0f))
                                    [
                                        SNew(STextBlock)
                                        .Text_Lambda([this]() { return FText::FromString(GM.IsValid() ? GM->SettingsDetailTitle : TEXT("显示模式")); })
                                        .Font(FontBold(22.0f)).ColorAndOpacity(White)
                                    ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 14.0f))
                                    [
                                        SNew(STextBlock)
                                        .Text_Lambda([this]() { return FText::FromString(GM.IsValid() ? GM->SettingsDetailMeta : TEXT("立即生效")); })
                                        .Font(FontBold(13.0f)).ColorAndOpacity(Pine)
                                    ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 14.0f))
                                    [ SNew(SBox).HeightOverride(1.0f)[ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge) ] ]
                                    + SVerticalBox::Slot().AutoHeight()
                                    [
                                        SNew(STextBlock)
                                        .Text_Lambda([this]() { return FText::FromString(GM.IsValid() ? GM->SettingsDetailBody : TEXT("")); })
                                        .Font(FontRegular(14.5f)).ColorAndOpacity(Soft).AutoWrapText(true)
                                    ]
                                    + SVerticalBox::Slot().FillHeight(1.0f)[ SNew(SSpacer) ]
                                    + SVerticalBox::Slot().AutoHeight()
                                    [
                                        SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonCard).Padding(FMargin(14.0f, 10.0f))
                                        [
                                            SNew(STextBlock)
                                            .Text(FText::FromString(TEXT("驾驶快捷键\nW/S 油门与刹车   A/D 转向   Q/E 倒/进挡   L 车灯（自动/常亮/关）   J 鸣笛   支持标准手柄\nC 切换视角   按住 V 后视   R 原地复位   Shift+R 重开   K 切换四季天时\nT 一键 AI 驾驶（转向/刹车即接管）   F9 实驾遥测   N 切电台   B 切歌   M 静音   Esc 暂停")))
                                            .Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub).AutoWrapText(true)
                                        ]
                                    ]
                                ]
                            ]
                        ]
                    ]
                    + SVerticalBox::Slot().AutoHeight()
                    [
                        MakeBottomFooter(
                            SNew(STextBlock).Text(FText::FromString(TEXT("Q / E 切换分类   ·   Esc 返回"))).Font(FontRegular(13.0f)).ColorAndOpacity(DarkSub),
                            SNew(STextBlock).Text(FText::FromString(TEXT("设置自动保存"))).Font(FontBold(13.0f)).ColorAndOpacity(Pine))
                    ]
                ];
        }

        // =========================================================================
        // Screen 5: 比赛暂停面板（Pause）
        // =========================================================================
        TSharedRef<SWidget> BuildPauseScreen()
        {
            return SNew(SOverlay)
                .Visibility_Lambda([this]()
                {
                    return (GM.IsValid() && GM->RacePhaseCode == 3 && !GM->bSettingsFromPause)
                        ? EVisibility::Visible : EVisibility::Collapsed;
                })
                + SOverlay::Slot().HAlign(HAlign_Left).VAlign(VAlign_Fill).Padding(FMargin(32.0f, 44.0f, 0.0f, 44.0f))
                [
                    SNew(SBox).WidthOverride(440.0f)
                    [
                        SNew(SBorder)
                        .BorderImage(&Surfaces().Dock)
                        .Padding(FMargin(32.0f, 30.0f))
                        [
                            SNew(SVerticalBox)
                            + SVerticalBox::Slot().AutoHeight()
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().AutoWidth()
                                [ SNew(SBox).WidthOverride(4.0f).HeightOverride(44.0f)[ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(Amber) ] ]
                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(14.0f, 0.0f, 0.0f, 0.0f))
                                [
                                    SNew(SVerticalBox)
                                    + SVerticalBox::Slot().AutoHeight()
                                    [
                                        SNew(STextBlock)
                                        .Text_Lambda([this]()
                                        {
                                            if (!GM.IsValid()) return FText::FromString(TEXT("正在比赛  /  沿海冲刺"));
                                            if (GM->AiArenaMode == TEXT("live_evo"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("3D 群车演化 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->AiArenaMode == TEXT("grand_prix"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("6 车 AI 锦标赛 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->AiArenaMode == TEXT("rival_1v1"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("1v1 宿敌对决 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->RunMode == TEXT("endless"))
                                            {
                                                return FText::FromString(FString::Printf(TEXT("无限高速  /  %s"), *GM->ActiveMapName));
                                            }
                                            if (GM->RunMode == TEXT("distance_challenge"))
                                            {
                                                return FText::FromString(FString::Printf(TEXT("5 公里挑战  /  %s"), *GM->ActiveMapName));
                                            }
                                            if (GM->RunMode == TEXT("free_drive"))
                                            {
                                                return FText::FromString(FString::Printf(TEXT("自由驾驶  /  %s"), *GM->ActiveMapName));
                                            }
                                            return FText::FromString(FString::Printf(TEXT("正在比赛  /  %s"), *GM->EventName));
                                        })
                                        .Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub)
                                    ]
                                    + SVerticalBox::Slot().AutoHeight()
                                    [
                                        SNew(STextBlock)
                                        .Text_Lambda([this]()
                                        {
                                            if (GM.IsValid() && (GM->RunMode == TEXT("free_drive") || GM->RunMode == TEXT("endless")))
                                            {
                                                return FText::FromString(TEXT("已暂停"));
                                            }
                                            return FText::FromString(TEXT("比赛已暂停"));
                                        })
                                        .Font(FontBold(32.0f)).ColorAndOpacity(White)
                                    ]
                                ]
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 30.0f, 0.0f, 14.0f))
                            [
                                MakeAtelierButtonText(TEXT("继续驾驶（Esc）"), true, [this]()
                                {
                                    if (GM.IsValid()) GM->SendSimpleCommand(TEXT("resume"));
                                    return FReply::Handled();
                                }, TEXT("atelier/icon-steering.png"), 60.0f)
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 12.0f))
                            [
                                MakeAtelierButton(
                                    TAttribute<FText>::CreateLambda([this]()
                                    {
                                        if (!GM.IsValid()) return FText::FromString(TEXT("实驾遥测（F9）"));
                                        const FString RecText = GM->bTelemetryRecording
                                            ? FString::Printf(TEXT("停止并导出遥测 · 已录 %d 拍（F9）"), GM->TelemetryFrames)
                                            : FString::Printf(TEXT("开始录制 120 Hz 实驾遥测（F9）· %s"), *GM->VehicleControllerMode);
                                        return FText::FromString(RecText);
                                    }),
                                    false,
                                    [this]()
                                    {
                                        if (GM.IsValid()) GM->SendSimpleCommand(TEXT("toggle_telemetry"));
                                        return FReply::Handled();
                                    }, TEXT("atelier/icon-settings.png"), 50.0f)
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 14.0f))
                            [
                                MakeAtelierButtonText(TEXT("系统设置"), false, [this]()
                                {
                                    if (GM.IsValid()) GM->NavigateTo(EAtelierScreen::Settings, true);
                                    return FReply::Handled();
                                }, TEXT("atelier/icon-sliders.png"), 58.0f)
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 14.0f))
                            [
                                MakeAtelierButtonText(TEXT("重新开始（R）"), false, [this]()
                                {
                                    if (GM.IsValid()) GM->SendSimpleCommand(TEXT("restart"));
                                    return FReply::Handled();
                                }, TEXT(""), 58.0f)
                            ]
                            + SVerticalBox::Slot().AutoHeight()
                            [
                                SNew(SVerticalBox)
                                .Visibility_Lambda([this]()
                                {
                                    const bool bIsEndless = GM.IsValid()
                                        && (GM->RunMode == TEXT("endless") || GM->RunMode == TEXT("distance_challenge"))
                                        && !GM->bAiTrainingTrial && !GM->bAiDemoRecording && GM->AiArenaMode == TEXT("normal");
                                    return bIsEndless ? EVisibility::Visible : EVisibility::Collapsed;
                                })
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 14.0f))
                                [
                                    MakeAtelierButtonText(TEXT("高速设置 / 换路"), false, [this]()
                                    {
                                        if (GM.IsValid())
                                        {
                                            GM->CurrentScreen = EAtelierScreen::EndlessHighway;
                                            GM->SendSimpleCommand(TEXT("menu"));
                                        }
                                        return FReply::Handled();
                                    }, TEXT("atelier/icon-highway.png"), 54.0f)
                                ]
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 14.0f))
                            [
                                MakeAtelierButton(
                                    TAttribute<FText>::CreateLambda([this]()
                                    {
                                        if (!GM.IsValid()) return FText::FromString(TEXT("返回主页"));
                                        if (GM->AiArenaMode == TEXT("live_evo")) return FText::FromString(TEXT("收兵保存并返回 AI 学院"));
                                        const bool bFromAi = (GM->bAiTrainingTrial || GM->bAiDemoRecording || GM->AiArenaMode != TEXT("normal"));
                                        return FText::FromString(bFromAi ? TEXT("返回 AI 车手学院") : TEXT("返回主页"));
                                    }),
                                    false,
                                    [this]()
                                    {
                                        if (GM.IsValid())
                                        {
                                            const bool bFromAi = (GM->bAiTrainingTrial || GM->bAiDemoRecording || GM->AiArenaMode != TEXT("normal"));
                                            GM->CurrentScreen = bFromAi ? EAtelierScreen::AiTraining : EAtelierScreen::Home;
                                            GM->SendSimpleCommand(TEXT("menu"));
                                        }
                                        return FReply::Handled();
                                    }, TEXT(""), 58.0f)
                            ]
                            + SVerticalBox::Slot().FillHeight(1.0f)[ SNew(SSpacer) ]
                            + SVerticalBox::Slot().AutoHeight()
                            [
                                MakeAtelierButtonText(TEXT("退出游戏"), false, [this]()
                                {
                                    PushAiStudioPrefsToHost();
                                    if (GM.IsValid()) GM->RequestQuitGame();
                                    return FReply::Handled();
                                }, TEXT(""), 48.0f)
                            ]
                        ]
                    ]
                ]
                + SOverlay::Slot().HAlign(HAlign_Right).VAlign(VAlign_Bottom).Padding(FMargin(0.0f, 0.0f, 34.0f, 44.0f))
                [
                    SNew(SBox).WidthOverride(340.0f)
                    [
                        SNew(SBorder)
                        .BorderImage(&Surfaces().Dock)
                        .Padding(FMargin(18.0f, 16.0f))
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth()
                            [ SNew(SBox).WidthOverride(4.0f).HeightOverride(48.0f)[ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(Amber) ] ]
                            + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(14.0f, 0.0f, 0.0f, 0.0f))
                            [
                                SNew(SVerticalBox)
                                + SVerticalBox::Slot().AutoHeight()
                                [
                                    SNew(STextBlock)
                                    .Text_Lambda([this]()
                                    {
                                        if (!GM.IsValid()) return FText::FromString(TEXT("沿海冲刺"));
                                        if (GM->AiArenaMode == TEXT("live_evo"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("3D 群车演化 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->AiArenaMode == TEXT("grand_prix"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("6 车 AI 锦标赛 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->AiArenaMode == TEXT("rival_1v1"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("1v1 宿敌对决 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->RunMode == TEXT("endless"))
                                        {
                                            const TCHAR* Prefix = GM->bAiTrainingTrial ? TEXT("训练试跑")
                                                : (GM->bAiDemoRecording ? TEXT("示范录制") : TEXT("无限高速"));
                                            return FText::FromString(FString::Printf(TEXT("%s · %s"), Prefix, *GM->ActiveMapName));
                                        }
                                        if (GM->RunMode == TEXT("distance_challenge"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("5 公里挑战 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->RunMode == TEXT("free_drive"))
                                        {
                                            const TCHAR* Prefix = GM->bAiTrainingTrial ? TEXT("训练试跑")
                                                : (GM->bAiDemoRecording ? TEXT("示范录制") : TEXT("自由驾驶"));
                                            return FText::FromString(FString::Printf(TEXT("%s · %s"), Prefix, *GM->ActiveMapName));
                                        }
                                        return FText::FromString(GM->EventName);
                                    })
                                    .Font(FontBold(19.0f)).ColorAndOpacity(White)
                                ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                [
                                    SNew(STextBlock)
                                    .Text_Lambda([this]()
                                    {
                                        if (!GM.IsValid()) return FText::GetEmpty();
                                        if (GM->RunMode == TEXT("endless") || GM->RunMode == TEXT("distance_challenge"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("已驶 %.2f km  ·  用时 %.1f s  ·  碰撞 %d"),
                                                GM->CarProgressM / 1000.0, GM->RaceElapsedS, GM->EndlessCollisions));
                                        }
                                        return FText::FromString(FString::Printf(TEXT("进度 %.0f / %.0f m  ·  用时 %.1f s"),
                                            GM->CarProgressM, GM->GoalDistanceM, GM->RaceElapsedS));
                                    })
                                    .Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub)
                                ]
                            ]
                        ]
                    ]
                ];
        }

        // =========================================================================
        // Screen 6: 赛事结算面板（Results）
        // =========================================================================
        TSharedRef<SWidget> BuildResultsScreen()
        {
            return SNew(SVerticalBox)
                .Visibility_Lambda([this]()
                {
                    return (GM.IsValid() && GM->RacePhaseCode == 4) ? EVisibility::Visible : EVisibility::Collapsed;
                })
                + SVerticalBox::Slot().FillHeight(1.0f)
                [
                    SNew(SOverlay)
                    + SOverlay::Slot().HAlign(HAlign_Left).VAlign(VAlign_Fill).Padding(FMargin(32.0f, 34.0f, 0.0f, 18.0f))
                    [
                        SNew(SBox).WidthOverride(456.0f)
                        [
                            SNew(SBorder)
                            .BorderImage(&Surfaces().Dock)
                            .Padding(FMargin(30.0f, 26.0f))
                            [
                                SNew(SVerticalBox)
                                + SVerticalBox::Slot().AutoHeight()
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().AutoWidth()
                                    [ SNew(SBox).WidthOverride(4.0f).HeightOverride(46.0f)[ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(Amber) ] ]
                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(FMargin(14.0f, 0.0f, 0.0f, 0.0f))
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(STextBlock)
                                            .Text_Lambda([this]()
                                            {
                                                if (!GM.IsValid()) return FText::FromString(TEXT("02 / 沿海冲刺"));
                                                if (GM->RunMode == TEXT("distance_challenge") || GM->RunMode == TEXT("endless"))
                                                {
                                                    return FText::FromString(FString::Printf(TEXT("无限高速 / %s"), *GM->ActiveMapName));
                                                }
                                                if (GM->RunMode == TEXT("time_trial"))
                                                {
                                                    return FText::FromString(FString::Printf(TEXT("环岛计时 / %s"), *GM->ActiveMapName));
                                                }
                                                const FSimEventItem* Ev = GM->FindEventById(GM->SelectedEventId);
                                                const int32 ChNum = Ev ? (Ev->Chapter + 1) : 2;
                                                return FText::FromString(FString::Printf(TEXT("%02d / %s"), ChNum, *GM->EventName));
                                            })
                                            .Font(FontRegular(14.0f)).ColorAndOpacity(DarkSub)
                                        ]
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(STextBlock)
                                            .Text_Lambda([this]() { return FText::FromString((GM.IsValid() && GM->LastResult.bSucceeded) ? TEXT("赛事完成") : TEXT("再试一次")); })
                                            .Font(FontBold(34.0f))
                                            .ColorAndOpacity_Lambda([this]() { return (GM.IsValid() && GM->LastResult.bSucceeded) ? White : Red; })
                                        ]
                                    ]
                                ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 18.0f, 0.0f, 6.0f))
                                [
                                    SNew(STextBlock)
                                    .Text_Lambda([this]() { return FText::FromString(FormatStars(GM.IsValid() ? GM->LastResult.Stars : 0)); })
                                    .Font(FontBold(48.0f)).ColorAndOpacity(Amber)
                                ]
                                + SVerticalBox::Slot().AutoHeight()
                                [ SNew(STextBlock).Text(FText::FromString(TEXT("本场用时"))).Font(FontRegular(14.0f)).ColorAndOpacity(DarkSub) ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 2.0f, 0.0f, 12.0f))
                                [
                                    SNew(STextBlock)
                                    .Text_Lambda([this]() { return FText::FromString(FString::Printf(TEXT("%.2f s"), GM.IsValid() ? GM->LastResult.Elapsed : 0.0)); })
                                    .Font(FontDisplay(44.0f)).ColorAndOpacity(White)
                                ]
                                + SVerticalBox::Slot().AutoHeight()
                                [
                                    SNew(SVerticalBox)
                                    .Visibility_Lambda([this]()
                                    {
                                        return (GM.IsValid() && GM->RunMode == TEXT("career"))
                                            ? EVisibility::Visible : EVisibility::Collapsed;
                                    })
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 14.0f))
                                    [ SNew(SBox).HeightOverride(1.0f)[ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonEdge) ] ]
                                    + SVerticalBox::Slot().AutoHeight()
                                    [
                                        SNew(SHorizontalBox)
                                        + SHorizontalBox::Slot().FillWidth(1.0f)
                                        [
                                            SNew(SVerticalBox)
                                            + SVerticalBox::Slot().AutoHeight()
                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("本场奖励"))).Font(FontRegular(13.0f)).ColorAndOpacity(DarkSub) ]
                                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 2.0f, 0.0f, 0.0f))
                                            [
                                                SNew(STextBlock)
                                                .Text_Lambda([this]() { return FText::FromString(FString::Printf(TEXT("+%d 积分"), GM.IsValid() ? GM->LastResult.CreditsEarned : 0)); })
                                                .Font(FontBold(26.0f)).ColorAndOpacity(Amber)
                                            ]
                                        ]
                                        + SHorizontalBox::Slot().AutoWidth().HAlign(HAlign_Right)
                                        [
                                            SNew(SVerticalBox)
                                            + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right)
                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("赛季进度"))).Font(FontRegular(13.0f)).ColorAndOpacity(DarkSub) ]
                                            + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right).Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                            [
                                                SNew(STextBlock)
                                                .Text_Lambda([this]() { return FText::FromString(FString::Printf(TEXT("★ %d / 18"), GM.IsValid() ? GM->TotalCareerStars : 0)); })
                                                .Font(FontBold(20.0f)).ColorAndOpacity(White)
                                            ]
                                        ]
                                    ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 10.0f, 0.0f, 16.0f))
                                    [
                                        SNew(SBox).HeightOverride(6.0f)
                                        [
                                            SNew(SProgressBar)
                                            .Style(&AtelierBarStyle())
                                            .BorderPadding(FVector2D::ZeroVector)
                                            .FillColorAndOpacity(Amber)
                                            .Percent_Lambda([this]() -> TOptional<float>
                                            {
                                                return GM.IsValid() ? FMath::Clamp(float(GM->TotalCareerStars) / 18.0f, 0.0f, 1.0f) : 0.0f;
                                            })
                                        ]
                                    ]
                                ]
                                + SVerticalBox::Slot().AutoHeight()
                                [
                                    SNew(STextBlock)
                                    .Text_Lambda([this]()
                                    {
                                        if (!GM.IsValid()) return FText::GetEmpty();
                                        FString Out = GM->LastResult.Reason;
                                        if (GM->LastResult.bHasBest)
                                        {
                                            Out += FString::Printf(TEXT("\n历史最佳：%.2f 秒（%d 星）"), GM->LastResult.BestSeconds, GM->LastResult.BestStars);
                                        }
                                        return FText::FromString(Out);
                                    })
                                    .Font(FontRegular(15.0f)).ColorAndOpacity(Soft).AutoWrapText(true)
                                ]
                            ]
                        ]
                    ]
                ]
                + SVerticalBox::Slot().AutoHeight()
                [
                    MakeBottomFooter(
                        SNew(STextBlock)
                        .Text_Lambda([this]()
                        {
                            const bool bIsEndless = GM.IsValid() && (GM->RunMode == TEXT("distance_challenge") || GM->RunMode == TEXT("endless"));
                            const bool bIsMap = GM.IsValid() && (GM->RunMode == TEXT("time_trial") || GM->RunMode == TEXT("free_drive"));
                            return FText::FromString(bIsEndless ? TEXT("R 重试本场   ·   Enter 返回高速") : (bIsMap ? TEXT("R 重试本场   ·   Enter 返回地图") : TEXT("R 重试本场   ·   Enter 返回赛事")));
                        })
                        .Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub),
                        SNew(SHorizontalBox)
                        + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(0.0f, 0.0f, 12.0f, 0.0f))
                        [
                            SNew(SBox).WidthOverride(150.0f)
                            [
                                MakeAtelierButtonText(TEXT("重试本场"), false, [this]()
                                {
                                    if (GM.IsValid()) GM->SendSimpleCommand(TEXT("restart"));
                                    return FReply::Handled();
                                }, TEXT(""), 50.0f)
                            ]
                        ]
                        + SHorizontalBox::Slot().AutoWidth().Padding(FMargin(0.0f, 0.0f, 12.0f, 0.0f))
                        [
                            SNew(SBox).WidthOverride(150.0f)
                            [
                                MakeAtelierButtonText(TEXT("车库调校"), false, [this]()
                                {
                                    if (GM.IsValid())
                                    {
                                        if (GM->RunMode == TEXT("distance_challenge") || GM->RunMode == TEXT("endless"))
                                        {
                                            GM->GarageReturnScreen = EAtelierScreen::EndlessHighway;
                                        }
                                        else if (GM->RunMode == TEXT("time_trial") || GM->RunMode == TEXT("free_drive"))
                                        {
                                            GM->GarageReturnScreen = EAtelierScreen::MapSelect;
                                        }
                                        else
                                        {
                                            GM->SyncBoardChapterToSelectedEvent();
                                            GM->GarageReturnScreen = EAtelierScreen::CareerBoard;
                                        }
                                        GM->CurrentScreen = EAtelierScreen::Garage;
                                        GM->SendSimpleCommand(TEXT("menu"));
                                    }
                                    return FReply::Handled();
                                }, TEXT(""), 50.0f)
                            ]
                        ]
                        + SHorizontalBox::Slot().AutoWidth()
                        [
                            SNew(SBox).WidthOverride(196.0f)
                            [
                                MakeAtelierButton(
                                    TAttribute<FText>::CreateLambda([this]()
                                    {
                                        const bool bIsEndless = GM.IsValid() && (GM->RunMode == TEXT("distance_challenge") || GM->RunMode == TEXT("endless"));
                                        const bool bIsMap = GM.IsValid() && (GM->RunMode == TEXT("time_trial") || GM->RunMode == TEXT("free_drive"));
                                        return FText::FromString(bIsEndless ? TEXT("返回无限高速") : (bIsMap ? TEXT("返回自由探索") : TEXT("返回生涯赛事")));
                                    }),
                                    true,
                                    [this]()
                                    {
                                        if (GM.IsValid())
                                        {
                                            if (GM->RunMode == TEXT("distance_challenge") || GM->RunMode == TEXT("endless"))
                                            {
                                                GM->CurrentScreen = EAtelierScreen::EndlessHighway;
                                            }
                                            else if (GM->RunMode == TEXT("time_trial") || GM->RunMode == TEXT("free_drive"))
                                            {
                                                GM->CurrentScreen = EAtelierScreen::MapSelect;
                                            }
                                            else
                                            {
                                                GM->SyncBoardChapterToSelectedEvent();
                                                GM->CurrentScreen = EAtelierScreen::CareerBoard;
                                            }
                                            GM->SendSimpleCommand(TEXT("menu"));
                                        }
                                        return FReply::Handled();
                                    },
                                    TEXT("atelier/icon-steering.png"),
                                    50.0f)
                            ]
                        ])
                ];
        }

        // =========================================================================
        // 零闪烁按需局部刷新（所有选中态/数值/进度条均用 Slate Lambda 实时绑定，绝不反复 ClearChildren）
        // =========================================================================
        static FString FormatSetupValue(double Val, int32 Decimals, const FString& Unit)
        {
            FString Num;
            if (Decimals <= 0) Num = FString::Printf(TEXT("%.0f"), Val);
            else if (Decimals == 1) Num = FString::Printf(TEXT("%.1f"), Val);
            else Num = FString::Printf(TEXT("%.2f"), Val);
            return Unit.IsEmpty() ? Num : FString::Printf(TEXT("%s %s"), *Num, *Unit);
        }

        void RebuildGarageSetupFields()
        {
            if (!GarageSetupFieldsBox.IsValid() || !GM.IsValid()) return;
            GarageSetupFieldsBox->ClearChildren();
            CachedSetupGroupKey = FString::Printf(TEXT("%s:%s:%d"), *GM->ActiveCarId, *GM->SelectedSetupGroup, GM->SetupFields.Num());

            for (const FSimSetupField& Field : GM->SetupFields)
            {
                if (Field.Group != GM->SelectedSetupGroup) continue;
                const FString FieldKey = Field.Key;
                const FString FieldTitle = Field.Title;
                const FString FieldUnit = Field.Unit;
                const double Low = Field.Low;
                const double High = Field.High;
                const int32 Dec = Field.Decimals;
                const bool bLocked = Field.bLocked;

                GarageSetupFieldsBox->AddSlot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 9.0f))
                [
                    SNew(SBorder)
                    .BorderImage(&Surfaces().CardIdle)
                    .Padding(FMargin(12.0f, 9.0f))
                    [
                        SNew(SVerticalBox)
                        + SVerticalBox::Slot().AutoHeight()
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                            [
                                SNew(STextBlock)
                                .Text(FText::FromString(FieldTitle))
                                .Font(FontBold(14.5f))
                                .ColorAndOpacity(bLocked ? DarkSub : White)
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(6.0f, 0.0f, 0.0f, 0.0f))
                            [
                                SNew(STextBlock)
                                .Text_Lambda([this, FieldKey, bLocked]()
                                {
                                    if (bLocked) return FText::FromString(TEXT("原厂特调"));
                                    if (!GM.IsValid()) return FText::GetEmpty();
                                    const FSimSetupField* F = GM->FindSetupField(FieldKey);
                                    if (!F) return FText::GetEmpty();
                                    const double Diff = F->Value - F->Stock;
                                    if (FMath::Abs(Diff) < FMath::Max(0.02, F->Step * 0.25))
                                    {
                                        return FText::FromString(TEXT("原厂"));
                                    }
                                    return FText::FromString(Diff > 0.0
                                        ? FString::Printf(TEXT("+%s"), *FormatSetupValue(Diff, F->Decimals, TEXT("")))
                                        : FormatSetupValue(Diff, F->Decimals, TEXT("")));
                                })
                                .Font(FontRegular(13.0f))
                                .ColorAndOpacity_Lambda([this, FieldKey, bLocked]() -> FSlateColor
                                {
                                    if (bLocked || !GM.IsValid()) return DarkSub;
                                    const FSimSetupField* F = GM->FindSetupField(FieldKey);
                                    if (!F || FMath::Abs(F->Value - F->Stock) < FMath::Max(0.02, F->Step * 0.25)) return DarkSub;
                                    return SteelText;
                                })
                            ]
                        ]
                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 6.0f, 0.0f, 0.0f))
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [
                                MakeStepArrow(TEXT("‹"), [this, FieldKey]()
                                {
                                    if (GM.IsValid()) GM->StepSetupField(FieldKey, -1);
                                },
                                TAttribute<bool>::CreateLambda([this, FieldKey, Low, bLocked]()
                                {
                                    if (bLocked || !GM.IsValid()) return false;
                                    const FSimSetupField* F = GM->FindSetupField(FieldKey);
                                    return F && F->Value > Low + 1e-4;
                                }))
                            ]
                            + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center).Padding(FMargin(10.0f, 0.0f))
                            [
                                SNew(SVerticalBox)
                                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Center)
                                [
                                    SNew(STextBlock)
                                    .Text_Lambda([this, FieldKey, FieldUnit, Dec]()
                                    {
                                        if (!GM.IsValid()) return FText::GetEmpty();
                                        const FSimSetupField* F = GM->FindSetupField(FieldKey);
                                        if (!F) return FText::GetEmpty();
                                        return FText::FromString(FormatSetupValue(F->Value, Dec, FieldUnit));
                                    })
                                    .Font(FontDisplay(15.0f))
                                    .ColorAndOpacity(bLocked ? DarkSub : Amber)
                                ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 5.0f, 0.0f, 0.0f))
                                [
                                    SNew(SBox).HeightOverride(4.0f)
                                    [
                                        SNew(SProgressBar)
                                        .Style(&AtelierBarStyle())
                                        .BorderPadding(FVector2D::ZeroVector)
                                        .FillColorAndOpacity(bLocked ? DarkSub : Amber)
                                        .Percent_Lambda([this, FieldKey, Low, High]() -> TOptional<float>
                                        {
                                            if (!GM.IsValid()) return 0.0f;
                                            const FSimSetupField* F = GM->FindSetupField(FieldKey);
                                            const double Span = FMath::Max(1e-4, High - Low);
                                            return F ? float(FMath::Clamp((F->Value - Low) / Span, 0.0, 1.0)) : 0.0f;
                                        })
                                    ]
                                ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 2.0f, 0.0f, 0.0f))
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().FillWidth(1.0f)
                                    [ SNew(STextBlock).Text(FText::FromString(FormatSetupValue(Low, Dec, TEXT("")))).Font(FontRegular(12.0f)).ColorAndOpacity(DarkLocked) ]
                                    + SHorizontalBox::Slot().AutoWidth()
                                    [ SNew(STextBlock).Text(FText::FromString(FormatSetupValue(High, Dec, TEXT("")))).Font(FontRegular(12.0f)).ColorAndOpacity(DarkLocked) ]
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                            [
                                MakeStepArrow(TEXT("›"), [this, FieldKey]()
                                {
                                    if (GM.IsValid()) GM->StepSetupField(FieldKey, 1);
                                },
                                TAttribute<bool>::CreateLambda([this, FieldKey, High, bLocked]()
                                {
                                    if (bLocked || !GM.IsValid()) return false;
                                    const FSimSetupField* F = GM->FindSetupField(FieldKey);
                                    return F && F->Value < High - 1e-4;
                                }))
                            ]
                        ]
                    ]
                ];
            }
        }

        void RebuildDynamicWidgets()
        {
            if (!GM.IsValid()) return;
            CachedRevision = GM->StateRevision;

            if (GM->GarageSubTab != CachedGarageSubTab)
            {
                CachedGarageSubTab = GM->GarageSubTab;
                if (GarageScrollBox.IsValid())
                {
                    GarageScrollBox->ScrollToStart();
                }
            }

            // 1. 车辆小缩略图仅在车型实际变化时换图（避免无关点击闪烁）
            if (GM->ActiveCarId != CachedMiniCarId)
            {
                CachedMiniCarId = GM->ActiveCarId;
                const FString ActiveThumb = CarThumbPath(GM->ActiveCarId);
                if (HomeMiniCarHost.IsValid())
                {
                    HomeMiniCarHost->SetContent(MakeIcon(ActiveThumb, 158.0f, 86.0f, FLinearColor(0.95f, 0.92f, 0.86f, 0.98f)));
                }
                if (GarageMiniCarHost.IsValid())
                {
                    GarageMiniCarHost->SetContent(MakeIcon(ActiveThumb, 132.0f, 76.0f, FLinearColor(0.95f, 0.92f, 0.86f, 0.98f)));
                }
            }

            // 2. 赛事预览图仅在所选赛事变化时更新
            const FSimEventItem* CurEv = GM->FindEventById(GM->SelectedEventId);
            const FString CurEvId = CurEv ? CurEv->Id : TEXT("coast-sprint");
            const FString EvPhotoKey = CurEv ? FString::Printf(TEXT("%s:%s"), *CurEv->Id, *CurEv->MapId) : CurEvId;
            if (EvPhotoKey != CachedEvPhotoId)
            {
                CachedEvPhotoId = EvPhotoKey;
                const FSlateBrush* B = ResolveEventBrush(CurEv);
                if (BoardPreviewPhotoHost.IsValid())
                {
                    BoardPreviewPhotoHost->SetContent(
                        B ? StaticCastSharedRef<SWidget>(SNew(SImage).Image(B))
                          : StaticCastSharedRef<SWidget>(SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonCard)));
                }
                if (BriefPhotoHost.IsValid())
                {
                    BriefPhotoHost->SetContent(
                        B ? StaticCastSharedRef<SWidget>(SNew(SImage).Image(B))
                          : StaticCastSharedRef<SWidget>(SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonCard)));
                }
            }

            // 2.5 地图选择页大图预览与 8 图 2×4 卡片网格
            const FSimMapItem* SelMap = GM->FindMapById(GM->SelectedMapId);
            const FString SelMapKey = SelMap ? FString::Printf(TEXT("%s:%s"), *SelMap->Id, *SelMap->Thumb) : TEXT("");
            if (!SelMapKey.IsEmpty() && SelMapKey != CachedMapPhotoId)
            {
                CachedMapPhotoId = SelMapKey;
                const FSlateBrush* MapB = ResolveMapBrush(SelMap);
                if (MapPreviewPhotoHost.IsValid())
                {
                    MapPreviewPhotoHost->SetContent(
                        MapB ? StaticCastSharedRef<SWidget>(SNew(SImage).Image(MapB))
                             : StaticCastSharedRef<SWidget>(SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonCard)));
                }
            }

            FString MapsKey = FString::Printf(TEXT("%d:%s"), GM->MapCatalog.Num(), *GM->ActiveMapId);
            for (const FSimMapItem& Map : GM->MapCatalog)
            {
                MapsKey += FString::Printf(TEXT("|%s:%s:%s:%s"), *Map.Id, *Map.Name, *Map.Theme, *Map.Category);
            }
            if (MapGridBox.IsValid() && GM->MapCatalog.Num() > 0 && MapsKey != CachedMapsKey)
            {
                CachedMapsKey = MapsKey;
                MapGridBox->ClearChildren();
                for (int32 RowStart = 0; RowStart < GM->MapCatalog.Num(); RowStart += 2)
                {
                    TSharedRef<SHorizontalBox> Row = SNew(SHorizontalBox);
                    for (int32 Col = 0; Col < 2; ++Col)
                    {
                        const int32 Idx = RowStart + Col;
                        if (Idx >= GM->MapCatalog.Num())
                        {
                            Row->AddSlot().FillWidth(1.0f).Padding(FMargin(Col == 0 ? 0.0f : 6.0f, 0.0f, Col == 1 ? 0.0f : 6.0f, 10.0f))
                            [ SNew(SSpacer) ];
                            continue;
                        }
                        const FSimMapItem& Map = GM->MapCatalog[Idx];
                        const FString MapId = Map.Id;
                        const bool bIsCurrent = GM->IsOnUeLevel(Map.UeLevel);
                        const FSlateBrush* ThumbB = ResolveMapBrush(&Map);

                        Row->AddSlot().FillWidth(1.0f).Padding(FMargin(Col == 0 ? 0.0f : 6.0f, 0.0f, Col == 1 ? 0.0f : 6.0f, 10.0f))
                        [
                            SNew(SButton)
                            .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                            .IsFocusable(false)
                            .ContentPadding(FMargin(0.0f))
                            .OnClicked_Lambda([this, MapId]()
                            {
                                if (GM.IsValid())
                                {
                                    if (GM->SelectedMapId != MapId)
                                    {
                                        GM->SelectedMapId = MapId;
                                        GM->SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                                        ++GM->StateRevision;
                                    }
                                }
                                return FReply::Handled();
                            })
                            [
                                SNew(SBox).HeightOverride(118.0f)
                                [
                                    SNew(SBorder)
                                    .BorderImage_Lambda([this, MapId]() -> const FSlateBrush*
                                    {
                                        const bool bSel = GM.IsValid() && GM->SelectedMapId == MapId;
                                        return bSel ? &Surfaces().CardActive : &Surfaces().CardIdle;
                                    })
                                    .Padding(FMargin(10.0f, 9.0f, 12.0f, 9.0f))
                                    [
                                        SNew(SHorizontalBox)
                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 12.0f, 0.0f))
                                        [
                                            SNew(SBox).WidthOverride(132.0f).HeightOverride(92.0f)
                                            [
                                                SNew(SImage).Image(ThumbB).ColorAndOpacity(FLinearColor(0.95f, 0.96f, 0.98f, 1.0f))
                                            ]
                                        ]
                                        + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                        [
                                            SNew(SVerticalBox)
                                            + SVerticalBox::Slot().AutoHeight()
                                            [
                                                SNew(SHorizontalBox)
                                                + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                                [
                                                    SNew(STextBlock)
                                                    .Text(FText::FromString(Map.Name))
                                                    .Font(FontBold(16.0f))
                                                    .ColorAndOpacity_Lambda([this, MapId]() -> FSlateColor
                                                    {
                                                        return (GM.IsValid() && GM->SelectedMapId == MapId) ? Amber : White;
                                                    })
                                                ]
                                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                                [
                                                    bIsCurrent
                                                        ? MakePillBadge(FText::FromString(TEXT("当前")), Obsidian, Pine, 10.0f)
                                                        : StaticCastSharedRef<SWidget>(SNew(SSpacer))
                                                ]
                                            ]
                                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                            [
                                                SNew(STextBlock)
                                                .Text(FText::FromString(Map.Theme))
                                                .Font(FontBold(13.5f))
                                                .ColorAndOpacity(SteelText)
                                            ]
                                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 5.0f, 0.0f, 0.0f))
                                            [
                                                SNew(STextBlock)
                                                .Text(FText::FromString(FString::Printf(TEXT("%s  ·  %s"), *Map.Category, *FormatMapLength(&Map))))
                                                .Font(FontRegular(13.0f))
                                                .ColorAndOpacity(DarkSub)
                                            ]
                                        ]
                                    ]
                                ]
                            ]
                        ];
                    }
                    MapGridBox->AddSlot().AutoHeight()[ Row ];
                }
            }

            // 2.6 无限高速专属页预览图按所选高速路段刷新
            const FSimMapItem* EndlessMap = GM->FindMapById(GM->SelectedEndlessMapId);
            const FString EndlessPhotoKey = EndlessMap ? FString::Printf(TEXT("%s:%s"), *EndlessMap->Id, *EndlessMap->Thumb) : GM->SelectedEndlessMapId;
            if (!EndlessPhotoKey.IsEmpty() && EndlessPhotoKey != CachedEndlessPhotoId)
            {
                CachedEndlessPhotoId = EndlessPhotoKey;
                const FSlateBrush* EndlessB = ResolveMapBrush(EndlessMap);
                if (EndlessPreviewPhotoHost.IsValid())
                {
                    EndlessPreviewPhotoHost->SetContent(
                        EndlessB ? StaticCastSharedRef<SWidget>(SNew(SImage).Image(EndlessB))
                                 : StaticCastSharedRef<SWidget>(SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonCard)));
                }
            }

            // 3. 生涯赛事列表在章节、赛事数或最佳成绩变化时重建，选中态全部 Lambda 绑定
            FString BoardKey = FString::Printf(TEXT("%d:%d:%d:%s"), GM->BoardChapter, GM->CareerEvents.Num(), GM->TotalCareerStars, *GM->ActiveMapId);
            for (const FSimEventItem& Ev : GM->CareerEvents)
            {
                if (Ev.Chapter == GM->BoardChapter)
                {
                    BoardKey += FString::Printf(TEXT("|%s:%d:%d:%.2f"), *Ev.Id, Ev.bHasBest ? 1 : 0, Ev.BestStars, Ev.BestSeconds);
                }
            }
            if (BoardEventsBox.IsValid() && BoardKey != CachedBoardKey)
            {
                CachedBoardKey = BoardKey;
                BoardEventsBox->ClearChildren();
                for (const FSimEventItem& Ev : GM->CareerEvents)
                {
                    if (Ev.Chapter != GM->BoardChapter) continue;
                    const FString EvId = Ev.Id;
                    const FSlateBrush* EvThumbB = ResolveEventBrush(&Ev);
                    FString MapTag = !Ev.MapTheme.IsEmpty() ? Ev.MapTheme : Ev.ChapterName;
                    if (MapTag.IsEmpty() && !Ev.MapId.IsEmpty())
                    {
                        if (const FSimMapItem* M = GM->FindMapById(Ev.MapId)) MapTag = M->Theme;
                    }
                    FString StatusStr = TEXT("待挑战");
                    FLinearColor StatusCol = SteelText;
                    if (Ev.bHasBest)
                    {
                        const TCHAR* M = (Ev.BestStars >= 3) ? TEXT("金") : (Ev.BestStars == 2 ? TEXT("银") : TEXT("铜"));
                        StatusStr = FString::Printf(TEXT("%s · %.2f s"), M, Ev.BestSeconds);
                        StatusCol = (Ev.BestStars >= 3) ? Amber : (Ev.BestStars == 2 ? Silver : Bronze);
                    }
                    BoardEventsBox->AddSlot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 10.0f))
                    [
                        SNew(SButton)
                        .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                        .IsFocusable(false)
                        .ContentPadding(FMargin(0.0f))
                        .OnClicked_Lambda([this, EvId]()
                        {
                            if (GM.IsValid() && GM->SelectedEventId != EvId)
                            {
                                GM->SelectedEventId = EvId;
                                GM->SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                                ++GM->StateRevision;
                            }
                            return FReply::Handled();
                        })
                        [
                            SNew(SBox).HeightOverride(84.0f)
                            [
                                SNew(SBorder)
                                .BorderImage_Lambda([this, EvId]() -> const FSlateBrush*
                                {
                                    const bool bSel = GM.IsValid() && GM->SelectedEventId == EvId;
                                    return bSel ? &Surfaces().CardActive : &Surfaces().CardIdle;
                                })
                                .Padding(FMargin(10.0f, 8.0f, 14.0f, 8.0f))
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 12.0f, 0.0f))
                                    [
                                        SNew(SBox).WidthOverride(104.0f).HeightOverride(64.0f)
                                        [
                                            SNew(SImage).Image(EvThumbB).ColorAndOpacity(White)
                                        ]
                                    ]
                                    + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(STextBlock)
                                            .Text(FText::FromString(Ev.Name))
                                            .Font(FontBold(17.5f))
                                            .ColorAndOpacity_Lambda([this, EvId]() -> FSlateColor
                                            {
                                                if (GM.IsValid() && GM->SelectedEventId == EvId) return Amber;
                                                return White;
                                            })
                                        ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 3.0f, 0.0f, 0.0f))
                                        [ SNew(STextBlock).Text(FText::FromString(FString::Printf(TEXT("%.0f m  ·  %s"), Ev.Distance, *MapTag))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                    ]
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(8.0f, 0.0f, 10.0f, 0.0f))
                                    [ SNew(STextBlock).Text(FText::FromString(StatusStr)).Font(FontBold(13.5f)).ColorAndOpacity(StatusCol) ]
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                    [
                                        SNew(SBox).WidthOverride(20.0f).HeightOverride(20.0f)
                                        [
                                            SNew(SImage).Image_Lambda([this, EvId]() -> const FSlateBrush*
                                            {
                                                const bool bSel = GM.IsValid() && GM->SelectedEventId == EvId;
                                                return bSel ? &Surfaces().RadioActive : &Surfaces().RadioIdle;
                                            })
                                        ]
                                    ]
                                ]
                            ]
                        ]
                    ];
                }
            }

            // 4. 简报奖牌行仅在所选赛事变化时更新
            if (BriefMedalsBox.IsValid() && CurEvId != CachedBriefEvId)
            {
                CachedBriefEvId = CurEvId;
                BriefMedalsBox->ClearChildren();
                const TCHAR* MedalLabels[3] = { TEXT("铜牌"), TEXT("银牌"), TEXT("金牌") };
                const FLinearColor MedalCols[3] = { Bronze, Silver, Amber };
                for (int32 i = 0; i < 3; ++i)
                {
                    FString TargetText = (i == 0) ? TEXT("在时限内抵达终点") : (i == 1 ? TEXT("用时 ≤ 65 秒") : TEXT("用时 ≤ 55 秒"));
                    if (CurEv && CurEv->Targets.IsValidIndex(i))
                    {
                        TargetText = CurEv->Targets[i];
                    }
                    BriefMedalsBox->AddSlot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 8.0f))
                    [
                        SNew(SBox).HeightOverride(56.0f)
                        [
                            SNew(SBorder)
                            .BorderImage(i == 2 ? &Surfaces().CardActive : &Surfaces().CardIdle)
                            .Padding(FMargin(10.0f, 8.0f, 16.0f, 8.0f))
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                [ SNew(SBox).WidthOverride(4.0f).HeightOverride(32.0f)[ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(MedalCols[i]) ] ]
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(12.0f, 0.0f))
                                [ SNew(STextBlock).Text(FText::FromString(MedalLabels[i])).Font(FontBold(16.5f)).ColorAndOpacity(MedalCols[i]) ]
                                + SHorizontalBox::Slot().FillWidth(1.0f)[ SNew(SSpacer) ]
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                [ SNew(STextBlock).Text(FText::FromString(TargetText)).Font(FontRegular(15.0f)).ColorAndOpacity(White) ]
                            ]
                        ]
                    ];
                }
            }

            // 5. 车库车辆列表仅构建一次，切换车辆时零重建、零闪烁
            if (GarageCarsBox.IsValid() && GM->GarageCars.Num() > 0 && GM->GarageCars.Num() != CachedCarsCount)
            {
                CachedCarsCount = GM->GarageCars.Num();
                GarageCarsBox->ClearChildren();
                for (const FSimCarItem& Car : GM->GarageCars)
                {
                    const FString CarId = Car.Id;
                    GarageCarsBox->AddSlot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 9.0f))
                    [
                        SNew(SButton)
                        .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                        .IsFocusable(false)
                        .ContentPadding(FMargin(0.0f))
                        .OnClicked_Lambda([this, CarId]()
                        {
                            if (GM.IsValid() && GM->ActiveCarId != CarId)
                            {
                                GM->SendJsonCommand(FString::Printf(TEXT("{\"op\":\"select_car\",\"design_id\":\"%s\"}"), *CarId));
                            }
                            return FReply::Handled();
                        })
                        [
                            SNew(SBox).HeightOverride(84.0f)
                            [
                                SNew(SBorder)
                                .BorderImage_Lambda([this, CarId]() -> const FSlateBrush*
                                {
                                    const bool bSel = GM.IsValid() && GM->ActiveCarId == CarId;
                                    return bSel ? &Surfaces().CardActive : &Surfaces().CardIdle;
                                })
                                .Padding(FMargin(10.0f, 8.0f, 14.0f, 8.0f))
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 10.0f, 0.0f))
                                    [ MakeIcon(CarThumbPath(Car.Id), 98.0f, 56.0f, FLinearColor(0.95f, 0.95f, 0.96f, 0.98f)) ]
                                    + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(STextBlock)
                                            .Text(FText::FromString(Car.Name))
                                            .Font(FontBold(16.0f))
                                            .ColorAndOpacity_Lambda([this, CarId]() -> FSlateColor
                                            {
                                                return (GM.IsValid() && GM->ActiveCarId == CarId) ? Amber : White;
                                            })
                                        ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 4.0f, 0.0f, 0.0f))
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 8.0f, 0.0f))
                                            [ MakePillBadge(FText::FromString(FString::Printf(TEXT("%s %d"), *Car.PiLetter, Car.PiScore)), SteelBg, SteelText, 11.0f, true) ]
                                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                            [
                                                SNew(STextBlock)
                                                .Text(FText::FromString(FString::Printf(TEXT("%d kW · %d kg"), Car.PowerKw, Car.MassKg)))
                                                .Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub)
                                            ]
                                        ]
                                    ]
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                    [
                                        SNew(SBox).WidthOverride(20.0f).HeightOverride(20.0f)
                                        [
                                            SNew(SImage).Image_Lambda([this, CarId]() -> const FSlateBrush*
                                            {
                                                const bool bSel = GM.IsValid() && GM->ActiveCarId == CarId;
                                                return bSel ? &Surfaces().RadioActive : &Surfaces().RadioIdle;
                                            })
                                        ]
                                    ]
                                ]
                            ]
                        ]
                    ];
                }
            }

            // 6. 车身颜色列表仅构建一次，选漆零重建、零闪烁
            if (GaragePaintsBox.IsValid() && GM->PaintList.Num() > 0 && GM->PaintList.Num() != CachedPaintsCount)
            {
                CachedPaintsCount = GM->PaintList.Num();
                GaragePaintsBox->ClearChildren();
                for (const FSimPaintItem& Paint : GM->PaintList)
                {
                    const int32 Idx = Paint.Index;
                    GaragePaintsBox->AddSlot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 9.0f))
                    [
                        SNew(SButton)
                        .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                        .IsFocusable(false)
                        .ContentPadding(FMargin(0.0f))
                        .OnClicked_Lambda([this, Idx]()
                        {
                            if (GM.IsValid())
                            {
                                GM->ActivePaintIndex = Idx;
                                GM->SendJsonCommand(FString::Printf(TEXT("{\"op\":\"select_paint\",\"paint_index\":%d}"), Idx));
                            }
                            return FReply::Handled();
                        })
                        [
                            SNew(SBox).HeightOverride(76.0f)
                            [
                                SNew(SBorder)
                                .BorderImage_Lambda([this, Idx]() -> const FSlateBrush*
                                {
                                    const bool bSel = GM.IsValid() && GM->ActivePaintIndex == Idx;
                                    return bSel ? &Surfaces().CardActive : &Surfaces().CardIdle;
                                })
                                .Padding(FMargin(14.0f, 10.0f))
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 14.0f, 0.0f))
                                    [ MakeIcon(FString::Printf(TEXT("garage-v2/paint-%d.png"), Idx), 50.0f, 50.0f) ]
                                    + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(STextBlock)
                                            .Text(FText::FromString(Paint.Name))
                                            .Font(FontBold(16.5f))
                                            .ColorAndOpacity_Lambda([this, Idx]() -> FSlateColor
                                            {
                                                return (GM.IsValid() && GM->ActivePaintIndex == Idx) ? Amber : White;
                                            })
                                        ]
                                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 2.0f, 0.0f, 0.0f))
                                        [ SNew(STextBlock).Text(FText::FromString(Paint.Note)).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                    ]
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                    [
                                        SNew(SBox).WidthOverride(20.0f).HeightOverride(20.0f)
                                        [
                                            SNew(SImage).Image_Lambda([this, Idx]() -> const FSlateBrush*
                                            {
                                                const bool bSel = GM.IsValid() && GM->ActivePaintIndex == Idx;
                                                return bSel ? &Surfaces().RadioActive : &Surfaces().RadioIdle;
                                            })
                                        ]
                                    ]
                                ]
                            ]
                        ]
                    ];
                }
            }

            // 7. 改装套件列表仅构建一次，已装配状态 Lambda 实时绑定
            if (GaragePartsBox.IsValid() && GM->TuningParts.Num() > 0 && GM->TuningParts.Num() != CachedPartsCount)
            {
                CachedPartsCount = GM->TuningParts.Num();
                GaragePartsBox->ClearChildren();
                for (const FSimPartItem& Part : GM->TuningParts)
                {
                    const FString PartId = Part.Id;
                    FString Img = TEXT("garage-v2/tire.png");
                    if (Part.Topic == TEXT("brakes")) Img = TEXT("garage-v2/brake.png");
                    else if (Part.Topic == TEXT("power")) Img = TEXT("garage-v2/power-part.png");
                    else if (Part.Topic == TEXT("suspension")) Img = TEXT("garage-v2/suspension-part.png");

                    GaragePartsBox->AddSlot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 10.0f))
                    [
                        SNew(SButton)
                        .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                        .IsFocusable(false)
                        .ContentPadding(FMargin(0.0f))
                        .IsEnabled_Lambda([this, PartId]() { return !GM.IsValid() || !GM->IsPartInstalled(PartId); })
                        .OnClicked_Lambda([this, PartId]()
                        {
                            if (GM.IsValid() && !GM->IsPartInstalled(PartId))
                            {
                                GM->SendJsonCommand(FString::Printf(TEXT("{\"op\":\"install_part\",\"part_id\":\"%s\"}"), *PartId));
                            }
                            return FReply::Handled();
                        })
                        [
                            SNew(SBorder)
                            .BorderImage_Lambda([this, PartId]() -> const FSlateBrush*
                            {
                                const bool bInst = GM.IsValid() && GM->IsPartInstalled(PartId);
                                return bInst ? &Surfaces().CardActive : &Surfaces().CardIdle;
                            })
                            .Padding(FMargin(12.0f, 10.0f))
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 12.0f, 0.0f))
                                [ MakeIcon(Img, 54.0f, 54.0f) ]
                                + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                [
                                    SNew(SVerticalBox)
                                    + SVerticalBox::Slot().AutoHeight()
                                    [
                                        SNew(SHorizontalBox)
                                        + SHorizontalBox::Slot().FillWidth(1.0f)
                                        [ SNew(STextBlock).Text(FText::FromString(Part.Name)).Font(FontBold(16.0f)).ColorAndOpacity(White) ]
                                        + SHorizontalBox::Slot().AutoWidth()
                                        [
                                            SNew(SBorder)
                                            .BorderImage(WhiteBox())
                                            .BorderBackgroundColor_Lambda([this, PartId]() -> FSlateColor
                                            {
                                                return (GM.IsValid() && GM->IsPartInstalled(PartId)) ? SteelBg : Obsidian;
                                            })
                                            .Padding(FMargin(8.0f, 3.0f))
                                            [
                                                SNew(STextBlock)
                                                .Text_Lambda([this, PartId]()
                                                {
                                                    return FText::FromString((GM.IsValid() && GM->IsPartInstalled(PartId)) ? TEXT("已装配") : TEXT("点击装配"));
                                                })
                                                .Font(FontBold(12.5f))
                                                .ColorAndOpacity_Lambda([this, PartId]() -> FSlateColor
                                                {
                                                    return (GM.IsValid() && GM->IsPartInstalled(PartId)) ? Pine : Amber;
                                                })
                                            ]
                                        ]
                                    ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 3.0f, 0.0f, 0.0f))
                                    [ SNew(STextBlock).Text(FText::FromString(Part.Hardware)).Font(FontBold(13.5f)).ColorAndOpacity(SteelText) ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 2.0f, 0.0f, 0.0f))
                                    [ SNew(STextBlock).Text(FText::FromString(Part.Desc)).Font(FontRegular(13.0f)).ColorAndOpacity(DarkSub).AutoWrapText(true) ]
                                ]
                            ]
                        ]
                    ];
                }
            }

            // 8. 专业调校 6 大分组标签（2 行 × 3 列）仅构建一次，选中态 Lambda 绑定
            if (GarageSetupGroupsBox.IsValid() && GM->SetupGroups.Num() > 0 && GM->SetupGroups.Num() != CachedSetupGroupsCount)
            {
                CachedSetupGroupsCount = GM->SetupGroups.Num();
                GarageSetupGroupsBox->ClearChildren();
                for (int32 RowStart = 0; RowStart < GM->SetupGroups.Num(); RowStart += 3)
                {
                    TSharedRef<SHorizontalBox> Row = SNew(SHorizontalBox);
                    for (int32 Col = 0; Col < 3; ++Col)
                    {
                        const int32 Idx = RowStart + Col;
                        if (Idx >= GM->SetupGroups.Num()) break;
                        const FString GrpId = GM->SetupGroups[Idx].Id;
                        const FString GrpTitle = GM->SetupGroups[Idx].Title;
                        Row->AddSlot().FillWidth(1.0f).Padding(FMargin(Col == 0 ? 0.0f : 3.0f, 0.0f, Col == 2 ? 0.0f : 3.0f, 6.0f))
                        [
                            SNew(SButton)
                            .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                            .IsFocusable(false)
                            .ContentPadding(FMargin(0.0f))
                            .OnClicked_Lambda([this, GrpId]()
                            {
                                if (GM.IsValid() && GM->SelectedSetupGroup != GrpId)
                                {
                                    GM->SelectedSetupGroup = GrpId;
                                    GM->SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                                    RebuildGarageSetupFields();
                                }
                                return FReply::Handled();
                            })
                            [
                                SNew(SBorder)
                                .BorderImage_Lambda([this, GrpId]() -> const FSlateBrush*
                                {
                                    const bool bSel = GM.IsValid() && GM->SelectedSetupGroup == GrpId;
                                    return bSel ? &Surfaces().CardActive : &Surfaces().CardIdle;
                                })
                                .Padding(FMargin(6.0f, 8.0f))
                                .HAlign(HAlign_Center)
                                [
                                    SNew(STextBlock)
                                    .Text(FText::FromString(GrpTitle))
                                    .Font(FontBold(13.5f))
                                    .ColorAndOpacity_Lambda([this, GrpId]() -> FSlateColor
                                    {
                                        return (GM.IsValid() && GM->SelectedSetupGroup == GrpId) ? Amber : Soft;
                                    })
                                ]
                            ]
                        ];
                    }
                    GarageSetupGroupsBox->AddSlot().AutoHeight()[ Row ];
                }
            }

            // 9. 当前调校分组的参数行：在切车、切换分组或首次加载时重建，步进调参零重建零闪烁
            const FString WantedSetupKey = FString::Printf(TEXT("%s:%s:%d"), *GM->ActiveCarId, *GM->SelectedSetupGroup, GM->SetupFields.Num());
            if (GarageSetupFieldsBox.IsValid() && GM->SetupFields.Num() > 0 && WantedSetupKey != CachedSetupGroupKey)
            {
                RebuildGarageSetupFields();
            }

            // 10. 实时底盘总览：只建一次，数值全部 Lambda 绑定
            if (GarageSpecsBox.IsValid() && !bSpecsBuilt)
            {
                bSpecsBuilt = true;
                GarageSpecsBox->ClearChildren();
                auto AddSpecRow = [this](const TCHAR* Label, TFunction<FString()> GetVal)
                {
                    GarageSpecsBox->AddSlot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 6.0f))
                    [
                        SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(CarbonCard).Padding(FMargin(12.0f, 7.0f))
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().FillWidth(1.0f)
                            [ SNew(STextBlock).Text(FText::FromString(Label)).Font(FontRegular(13.0f)).ColorAndOpacity(DarkSub) ]
                            + SHorizontalBox::Slot().AutoWidth()
                            [
                                SNew(STextBlock)
                                .Text_Lambda([GetVal]() { return FText::FromString(GetVal()); })
                                .Font(FontDisplay(14.0f)).ColorAndOpacity(White)
                            ]
                        ]
                    ];
                };
                AddSpecRow(TEXT("驱动形式"), [this]() { return GM.IsValid() ? GM->ActiveCarDrive : TEXT("-"); });
                AddSpecRow(TEXT("整备质量"), [this]() { return FString::Printf(TEXT("%d kg"), GM.IsValid() ? GM->ActiveCarMassKg : 0); });
                AddSpecRow(TEXT("峰值功率 / 扭矩"), [this]() { return FString::Printf(TEXT("%d kW  ·  %d N·m"), GM.IsValid() ? GM->ActiveCarPowerKw : 0, GM.IsValid() ? GM->ActiveCarTorqueNm : 0); });
                AddSpecRow(TEXT("前 / 后侧偏刚度"), [this]() { return FString::Printf(TEXT("%.1f / %.1f kN/rad"), GM.IsValid() ? GM->FrontStiffnessKn : 0.0, GM.IsValid() ? GM->RearStiffnessKn : 0.0); });
                AddSpecRow(TEXT("制动分配 / 扭矩"), [this]() { return FString::Printf(TEXT("%d%%  ·  %d N·m"), GM.IsValid() ? GM->FrontBrakePct : 0, GM.IsValid() ? GM->BrakeTorqueNm : 0); });
                AddSpecRow(TEXT("弹簧刚度 / 轮径"), [this]() { return FString::Printf(TEXT("%.1f kN/m  ·  %d mm"), GM.IsValid() ? GM->SpringKn : 0.0, GM.IsValid() ? GM->WheelRadiusMm : 0); });
            }

            // 11. 设置页列表仅在切换分类时重建，每项数值与进度条全部 Lambda 原地刷新（零闪烁！）
            if (GM->SettingsCategory != CachedSettingsCat)
            {
                RebuildSettingsRows();
            }

            // 12. AI 训练工坊状态回填与车手名册刷新（随每次 STATE 修订独立触发，不再错误挂在设置页重建内！）
            RebuildAiStudioWidgets();
        }

        // 开关型设置行（动态 Lambda 绑定值文案，点击原地刷新零闪烁）
        void AddToggleSettingRow(
            const FString& Title,
            const FString& Sub,
            TFunction<FString()> GetValueText,
            const FString& DetailBody,
            const FString& DetailMeta,
            TFunction<void()> OnToggle)
        {
            if (!SettingsRowsBox.IsValid()) return;
            TSharedPtr<SButton> Btn;
            SAssignNew(Btn, SButton)
                .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                .IsFocusable(false)
                .ContentPadding(FMargin(0.0f))
                .OnHovered_Lambda([this, Title, DetailBody, DetailMeta]()
                {
                    if (GM.IsValid())
                    {
                        GM->SettingsDetailTitle = Title;
                        GM->SettingsDetailBody = DetailBody;
                        GM->SettingsDetailMeta = DetailMeta;
                    }
                })
                .OnClicked_Lambda([OnToggle]() { OnToggle(); return FReply::Handled(); });

            TWeakPtr<SButton> WeakBtn = Btn;
            Btn->SetContent(
                SNew(SBorder)
                .BorderImage_Lambda([WeakBtn]() -> const FSlateBrush*
                {
                    const bool bHov = WeakBtn.IsValid() && WeakBtn.Pin()->IsHovered();
                    return bHov ? &Surfaces().CardActive : &Surfaces().CardIdle;
                })
                .Padding(FMargin(18.0f, 13.0f))
                [
                    SNew(SHorizontalBox)
                    + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                    [
                        SNew(SVerticalBox)
                        + SVerticalBox::Slot().AutoHeight()
                        [ SNew(STextBlock).Text(FText::FromString(Title)).Font(FontBold(16.0f)).ColorAndOpacity(White) ]
                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 3.0f, 0.0f, 0.0f))
                        [ SNew(STextBlock).Text(FText::FromString(Sub)).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                    ]
                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(14.0f, 0.0f, 0.0f, 0.0f))
                    [
                        SNew(STextBlock)
                        .Text_Lambda([GetValueText]() { return FText::FromString(GetValueText()); })
                        .Font(FontBold(15.5f)).ColorAndOpacity(Amber)
                    ]
                ]
            );
            SettingsRowsBox->AddSlot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 10.0f))[ Btn.ToSharedRef() ];
        }

        // 双向步进设置行（动态 Lambda 绑定文案、禁用态与进度条，悬停与点击同步更新右侧说明）
        void AddStepperSettingRow(
            const FString& Title,
            const FString& Sub,
            TFunction<FString()> GetValueText,
            const FString& DetailBody,
            const FString& DetailMeta,
            TFunction<void()> OnPrev,
            TFunction<void()> OnNext,
            TFunction<float()> GetProgress = nullptr,
            TAttribute<bool> PrevEnabled = true,
            TAttribute<bool> NextEnabled = true)
        {
            if (!SettingsRowsBox.IsValid()) return;

            auto ShowDetail = [this, Title, DetailBody, DetailMeta]()
            {
                if (GM.IsValid())
                {
                    GM->SettingsDetailTitle = Title;
                    GM->SettingsDetailBody = DetailBody;
                    GM->SettingsDetailMeta = DetailMeta;
                }
            };

            TSharedRef<SVerticalBox> ValueCol = SNew(SVerticalBox)
                + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Center)
                [
                    SNew(SHorizontalBox)
                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                    [
                        MakeStepArrow(TEXT("‹"), [OnPrev, ShowDetail]()
                        {
                            ShowDetail();
                            OnPrev();
                        }, PrevEnabled)
                    ]
                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(10.0f, 0.0f))
                    [
                        SNew(SBox).MinDesiredWidth(134.0f).HAlign(HAlign_Center)
                        [
                            SNew(STextBlock)
                            .Text_Lambda([GetValueText]() { return FText::FromString(GetValueText()); })
                            .Font(FontBold(15.0f))
                            .ColorAndOpacity_Lambda([PrevEnabled, NextEnabled]() -> FSlateColor
                            {
                                return (PrevEnabled.Get(true) || NextEnabled.Get(true)) ? Amber : DarkSub;
                            })
                        ]
                    ]
                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                    [
                        MakeStepArrow(TEXT("›"), [OnNext, ShowDetail]()
                        {
                            ShowDetail();
                            OnNext();
                        }, NextEnabled)
                    ]
                ];

            if (GetProgress)
            {
                ValueCol->AddSlot().AutoHeight().HAlign(HAlign_Center).Padding(FMargin(0.0f, 6.0f, 0.0f, 0.0f))
                [
                    SNew(SBox).WidthOverride(190.0f).HeightOverride(4.0f)
                    [
                        SNew(SProgressBar)
                        .Style(&AtelierBarStyle())
                        .BorderPadding(FVector2D::ZeroVector)
                        .FillColorAndOpacity(Amber)
                        .Percent_Lambda([GetProgress]() -> TOptional<float> { return FMath::Clamp(GetProgress(), 0.0f, 1.0f); })
                    ]
                ];
            }

            TSharedPtr<SBorder> RowCard;
            SAssignNew(RowCard, SBorder)
                .Padding(FMargin(18.0f, 12.0f))
                .OnMouseMove_Lambda([this, Title, DetailBody, DetailMeta](const FGeometry&, const FPointerEvent&)
                {
                    if (GM.IsValid() && GM->SettingsDetailTitle != Title)
                    {
                        GM->SettingsDetailTitle = Title;
                        GM->SettingsDetailBody = DetailBody;
                        GM->SettingsDetailMeta = DetailMeta;
                    }
                    return FReply::Unhandled();
                })
                [
                    SNew(SHorizontalBox)
                    + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                    [
                        SNew(SVerticalBox)
                        + SVerticalBox::Slot().AutoHeight()
                        [ SNew(STextBlock).Text(FText::FromString(Title)).Font(FontBold(16.0f)).ColorAndOpacity(White) ]
                        + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 3.0f, 0.0f, 0.0f))
                        [ SNew(STextBlock).Text(FText::FromString(Sub)).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                    ]
                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(14.0f, 0.0f, 0.0f, 0.0f))
                    [ ValueCol ]
                ];

            TWeakPtr<SBorder> WeakCard = RowCard;
            RowCard->SetBorderImage(TAttribute<const FSlateBrush*>::CreateLambda([WeakCard]() -> const FSlateBrush*
            {
                const bool bHov = WeakCard.IsValid() && WeakCard.Pin()->IsHovered();
                return bHov ? &Surfaces().CardActive : &Surfaces().CardIdle;
            }));

            SettingsRowsBox->AddSlot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 10.0f))[ RowCard.ToSharedRef() ];
        }

        void RebuildSettingsRows()
        {
            if (!SettingsRowsBox.IsValid() || !GM.IsValid()) return;
            CachedSettingsCat = GM->SettingsCategory;
            GM->ResetSettingsDetailForCategory();
            SettingsRowsBox->ClearChildren();

            if (GM->SettingsCategory == 0)
            {
                AddStepperSettingRow(TEXT("显示模式"), TEXT("窗口、无边框或独占全屏"),
                    [this]() { static const TCHAR* L[3] = { TEXT("窗口模式"), TEXT("无边框全屏"), TEXT("独占全屏") }; return FString(L[FMath::Clamp(GM.IsValid() ? GM->WindowModeIdx : 0, 0, 2)]); },
                    TEXT("在窗口、无边框全屏或独占全屏之间切换。无边框全屏兼顾切屏便捷与沉浸感。"),
                    TEXT("默认：窗口模式  ·  立即生效"),
                    [this]() { if (GM.IsValid()) GM->StepWindowMode(-1); },
                    [this]() { if (GM.IsValid()) GM->StepWindowMode(1); });

                TAttribute<bool> ResAdjustable = TAttribute<bool>::CreateLambda([this]()
                {
                    return !GM.IsValid() || GM->WindowModeIdx != 1;
                });
                AddStepperSettingRow(TEXT("渲染分辨率"), TEXT("窗口或全屏显示尺寸"),
                    [this]()
                    {
                        const FIntPoint Size = GM.IsValid() ? GM->GetDisplayResolution() : FIntPoint(1600, 900);
                        if (GM.IsValid() && GM->WindowModeIdx == 1)
                        {
                            return FString::Printf(TEXT("桌面 %d × %d"), Size.X, Size.Y);
                        }
                        return FString::Printf(TEXT("%d × %d"), Size.X, Size.Y);
                    },
                    TEXT("选择窗口或独占全屏下的显示尺寸。无边框全屏自动跟随显示器桌面分辨率。"),
                    TEXT("默认：1600 × 900  ·  立即生效"),
                    [this]() { if (GM.IsValid()) GM->StepResolution(-1); },
                    [this]() { if (GM.IsValid()) GM->StepResolution(1); },
                    nullptr,
                    ResAdjustable,
                    ResAdjustable);

                AddStepperSettingRow(TEXT("画质预设"), TEXT("整体光影、阴影与植被渲染档位"),
                    [this]() { static const TCHAR* L[3] = { TEXT("流畅"), TEXT("均衡"), TEXT("高画质") }; return FString(L[FMath::Clamp(GM.IsValid() ? GM->QualityPresetIdx : 1, 0, 2)]); },
                    TEXT("流畅档优先锁定高帧率；均衡档兼顾海岸光影质感与稳定帧时；高画质档开启更精细的阴影与远景植被。"),
                    TEXT("默认：均衡  ·  立即生效"),
                    [this]() { if (GM.IsValid()) GM->StepQualityPreset(-1); },
                    [this]() { if (GM.IsValid()) GM->StepQualityPreset(1); },
                    [this]() { const int32 Q = GM.IsValid() ? GM->QualityPresetIdx : 1; return Q == 0 ? 0.35f : (Q == 1 ? 0.70f : 1.0f); });

                AddStepperSettingRow(TEXT("画面清晰度"), TEXT("平衡清晰度与帧率表现"),
                    [this]() { static const TCHAR* L[3] = { TEXT("流畅 (75%)"), TEXT("均衡 (85%)"), TEXT("清晰 (100%)") }; return FString(L[FMath::Clamp(GM.IsValid() ? GM->ScreenPctIdx : 2, 0, 2)]); },
                    TEXT("在画面锐度与帧率之间平衡。默认原生 100% 清晰渲染，高分辨率显示器可选“均衡”提帧。"),
                    TEXT("默认：清晰 (100%)  ·  立即生效"),
                    [this]() { if (GM.IsValid()) GM->StepScreenPercentage(-1); },
                    [this]() { if (GM.IsValid()) GM->StepScreenPercentage(1); },
                    [this]() { const int32 P = GM.IsValid() ? GM->ScreenPctIdx : 2; return P == 0 ? 0.75f : (P == 1 ? 0.85f : 1.0f); });

                AddStepperSettingRow(TEXT("帧率上限"), TEXT("限制最高渲染帧率"),
                    [this]() { static const TCHAR* L[4] = { TEXT("60 FPS"), TEXT("90 FPS"), TEXT("120 FPS"), TEXT("不限") }; return FString(L[FMath::Clamp(GM.IsValid() ? GM->FpsLimitIdx : 2, 0, 3)]); },
                    TEXT("限制最高画面帧率以兼顾流畅手感与显卡散热。"),
                    TEXT("默认：120 FPS  ·  立即生效"),
                    [this]() { if (GM.IsValid()) GM->StepFpsLimit(-1); },
                    [this]() { if (GM.IsValid()) GM->StepFpsLimit(1); });
            }
            else if (GM->SettingsCategory == 1)
            {
                auto SendAudioField = [this](const TCHAR* Key, int32 Val)
                {
                    if (GM.IsValid())
                    {
                        const int32 Clamped = FMath::Clamp(Val, 0, 100);
                        GM->SendJsonCommand(FString::Printf(TEXT("{\"op\":\"set_audio\",\"%s\":%d}"), Key, Clamped));
                    }
                };

                auto AddVolumeRow = [&](const TCHAR* Title, const TCHAR* Sub, const TCHAR* Detail, const TCHAR* Meta, const TCHAR* Key, int32 ACareerBridgeGameMode::* Field)
                {
                    AddStepperSettingRow(Title, Sub,
                        [this, Field]() { return FString::Printf(TEXT("%d%%"), GM.IsValid() ? GM.Get()->*Field : 100); },
                        Detail, Meta,
                        [this, SendAudioField, Key, Field]()
                        {
                            if (!GM.IsValid()) return;
                            const int32 Next = FMath::Clamp(GM.Get()->*Field - 10, 0, 100);
                            if (Next != GM.Get()->*Field) { GM.Get()->*Field = Next; SendAudioField(Key, Next); }
                        },
                        [this, SendAudioField, Key, Field]()
                        {
                            if (!GM.IsValid()) return;
                            const int32 Next = FMath::Clamp(GM.Get()->*Field + 10, 0, 100);
                            if (Next != GM.Get()->*Field) { GM.Get()->*Field = Next; SendAudioField(Key, Next); }
                        },
                        [this, Field]() { return (GM.IsValid() ? GM.Get()->*Field : 100) / 100.0f; },
                        TAttribute<bool>::CreateLambda([this, Field]() { return !GM.IsValid() || GM.Get()->*Field > 0; }),
                        TAttribute<bool>::CreateLambda([this, Field]() { return !GM.IsValid() || GM.Get()->*Field < 100; }));
                };

                AddVolumeRow(TEXT("主音量"), TEXT("全部音频通道总输出"),
                    TEXT("全局总音量。归零时静音引擎、胎噪、碰撞、电台与提示音。"),
                    TEXT("默认：100%  ·  立即生效"), TEXT("master"), &ACareerBridgeGameMode::MasterVolume);

                AddVolumeRow(TEXT("效果音总量"), TEXT("非音乐类音效总比例"),
                    TEXT("控制碰撞、擦碰、引擎与界面提示音的总体音量比例。"),
                    TEXT("默认：100%  ·  立即生效"), TEXT("effects"), &ACareerBridgeGameMode::EffectsVolume);

                AddVolumeRow(TEXT("引擎与轮胎"), TEXT("发动机声浪、胎噪与风噪"),
                    TEXT("单独调节驾驶时的动力声浪与轮胎滑移反馈。"),
                    TEXT("默认：100%  ·  立即生效"), TEXT("engine"), &ACareerBridgeGameMode::EngineVolume);

                AddVolumeRow(TEXT("车载音乐"), TEXT("电台曲目与首页背景音乐"),
                    TEXT("调节电台与菜单音乐音量。停留本页期间会实时试听当前电台。"),
                    TEXT("默认：55%  ·  立即生效"), TEXT("music"), &ACareerBridgeGameMode::MusicVolume);

                AddVolumeRow(TEXT("界面与赛事提示音"), TEXT("菜单、倒计时与完赛短音"),
                    TEXT("调节菜单操作、发车 3-2-1 倒计时与完赛提示短音量。"),
                    TEXT("默认：100%  ·  立即生效"), TEXT("ui"), &ACareerBridgeGameMode::UiVolume);

                AddStepperSettingRow(TEXT("车载电台"), TEXT("6 大主题电台含场景随行（N 切台）"),
                    [this]() { return GM.IsValid() ? GM->RadioStationName : TEXT("海岸 FM"); },
                    TEXT("在海岸 FM、夜驰 FM、疾速 FM、晴野 FM、黑胶爵士 FM 与场景随行 FM 间切换，暂停自动续播。选择“关闭”仅保留引擎与环境声。"),
                    TEXT("默认：海岸 FM  ·  立即生效"),
                    [this]() { if (GM.IsValid()) GM->SendJsonCommand(TEXT("{\"op\":\"cycle_radio\",\"step\":-1}")); },
                    [this]() { if (GM.IsValid()) GM->SendJsonCommand(TEXT("{\"op\":\"cycle_radio\",\"step\":1}")); });

                AddStepperSettingRow(TEXT("当前曲目"), TEXT("电台多曲连播，驾驶/菜单均可按 B 切歌"),
                    [this]()
                    {
                        if (!GM.IsValid()) return FString(TEXT("Bossa Antigua"));
                        if (GM->RadioStation == 0 || GM->RadioTrackTitle.IsEmpty()) return FString(TEXT("电台已关闭"));
                        if (!GM->RadioTrackPos.IsEmpty())
                        {
                            return FString::Printf(TEXT("%s (%s)"), *GM->RadioTrackTitle, *GM->RadioTrackPos);
                        }
                        return GM->RadioTrackTitle;
                    },
                    TEXT("在当前电台或场景歌单内切换上一首 / 下一首。全部曲目为 CC0 / CC BY 4.0 开源免版税音乐，统一 -18 LUFS 响度标准。"),
                    TEXT("快捷键：B 下一首  ·  立即生效"),
                    [this]() { if (GM.IsValid()) GM->SendJsonCommand(TEXT("{\"op\":\"next_track\",\"step\":-1}")); },
                    [this]() { if (GM.IsValid()) GM->SendJsonCommand(TEXT("{\"op\":\"next_track\",\"step\":1}")); });

                AddToggleSettingRow(TEXT("快速静音（M）"), TEXT("临时静音全部声音"),
                    [this]() { return (GM.IsValid() && GM->bAudioMuted) ? TEXT("开启") : TEXT("关闭"); },
                    TEXT("一键静音全部声音，不影响你保存的各轨道音量配置。"),
                    TEXT("默认：关闭  ·  立即生效"),
                    [this]() { if (GM.IsValid()) { GM->bAudioMuted = !GM->bAudioMuted; GM->SendSimpleCommand(TEXT("toggle_mute")); } });
            }
            else if (GM->SettingsCategory == 2)
            {
                AddToggleSettingRow(TEXT("驾驶模式"), TEXT("键盘转向响应风格"),
                    [this]() { return (GM.IsValid() && GM->DrivingModeStr == TEXT("simulation")) ? TEXT("困难模拟") : TEXT("游戏驾驶"); },
                    TEXT("游戏驾驶针对键盘做了渐进转向与防抖优化；困难模拟关闭速度敏感转向辅助，更具挑战性。"),
                    TEXT("默认：游戏驾驶  ·  下次发车生效"),
                    [this]()
                    {
                        if (!GM.IsValid()) return;
                        const FString Next = (GM->DrivingModeStr == TEXT("simulation")) ? TEXT("game") : TEXT("simulation");
                        GM->DrivingModeStr = Next;
                        GM->SendJsonCommand(FString::Printf(TEXT("{\"op\":\"set_driving_mode\",\"mode\":\"%s\"}"), *Next));
                    });

                AddToggleSettingRow(TEXT("ABS 防抱死制动"), TEXT("全力刹车时保留前轮转向能力"),
                    [this]() { return (GM.IsValid() && GM->bAbsEnabled) ? TEXT("开启") : TEXT("关闭"); },
                    TEXT("急刹时防止车轮抱死推头，让你在重刹入弯时仍能修正车头方向。"),
                    TEXT("默认：开启  ·  下次发车生效"),
                    [this]() { if (GM.IsValid()) { GM->bAbsEnabled = !GM->bAbsEnabled; GM->SendJsonCommand(TEXT("{\"op\":\"toggle_assist\",\"assist\":\"abs\"}")); } });

                AddToggleSettingRow(TEXT("TCS 牵引力控制"), TEXT("出弯大油门时抑制驱动轮空转"),
                    [this]() { return (GM.IsValid() && GM->bTcsEnabled) ? TEXT("开启") : TEXT("关闭"); },
                    TEXT("加速打滑瞬间平顺控制驱动力，减少大马力后驱车出弯甩尾风险。"),
                    TEXT("默认：开启  ·  下次发车生效"),
                    [this]() { if (GM.IsValid()) { GM->bTcsEnabled = !GM->bTcsEnabled; GM->SendJsonCommand(TEXT("{\"op\":\"toggle_assist\",\"assist\":\"tcs\"}")); } });

                AddToggleSettingRow(TEXT("ESC 车身稳定控制"), TEXT("监测车身偏摆并分轮纠偏"),
                    [this]() { return (GM.IsValid() && GM->bEscEnabled) ? TEXT("开启") : TEXT("关闭"); },
                    TEXT("当车辆出现明显转向过度或不足时自动施加差动制动，协助稳住车身姿态。"),
                    TEXT("默认：开启  ·  下次发车生效"),
                    [this]() { if (GM.IsValid()) { GM->bEscEnabled = !GM->bEscEnabled; GM->SendJsonCommand(TEXT("{\"op\":\"toggle_assist\",\"assist\":\"esc\"}")); } });

                AddStepperSettingRow(TEXT("手柄转向死区"), TEXT("过滤左摇杆中心微小漂移"),
                    [this]() { return FString::Printf(TEXT("%d%%"), GM.IsValid() ? FMath::RoundToInt(GM->GamepadDeadzone * 100.0) : 10); },
                    TEXT("调节标准手柄左摇杆中心死区（0%–30%），过滤摇杆轻微回中误差，确保直道不跑偏。"),
                    TEXT("默认：10%  ·  立即生效"),
                    [this]() { if (GM.IsValid()) GM->AdjustGamepadDeadzone(-1); },
                    [this]() { if (GM.IsValid()) GM->AdjustGamepadDeadzone(1); },
                    [this]() { return float(GM.IsValid() ? GM->GamepadDeadzone : 0.10) / 0.30f; },
                    TAttribute<bool>::CreateLambda([this]() { return !GM.IsValid() || GM->GamepadDeadzone > 0.005; }),
                    TAttribute<bool>::CreateLambda([this]() { return !GM.IsValid() || GM->GamepadDeadzone < 0.295; }));

                AddStepperSettingRow(TEXT("手柄转向线性度"), TEXT("平衡中心区微调精度与大角转向速率"),
                    [this]() { return FString::Printf(TEXT("%.1f"), GM.IsValid() ? GM->GamepadSteerExponent : 1.5); },
                    TEXT("调节手柄转向响应曲线指数（1.0 为纯线性，1.5 中心更细腻，2.5 高速微调更稳）。"),
                    TEXT("默认：1.5  ·  立即生效"),
                    [this]() { if (GM.IsValid()) GM->AdjustGamepadSteerExponent(-1); },
                    [this]() { if (GM.IsValid()) GM->AdjustGamepadSteerExponent(1); },
                    [this]() { return float((GM.IsValid() ? GM->GamepadSteerExponent : 1.5) - 1.0) / 1.5f; },
                    TAttribute<bool>::CreateLambda([this]() { return !GM.IsValid() || GM->GamepadSteerExponent > 1.05; }),
                    TAttribute<bool>::CreateLambda([this]() { return !GM.IsValid() || GM->GamepadSteerExponent < 2.45; }));
            }
            else
            {
                AddStepperSettingRow(TEXT("默认驾驶视角"), TEXT("三档追车视角或 3D 驾驶舱（行驶中按 C 切换）"),
                    [this]() { return GM.IsValid() ? GM->GetCameraModeLabel() : TEXT("标准追车"); },
                    TEXT("选择默认驾驶视角：标准追车、远景追车、宽广远景或 3D 驾驶舱。行驶途中随时按 C 键切换。"),
                    TEXT("默认：标准追车  ·  立即生效"),
                    [this]() { if (GM.IsValid()) GM->CycleCameraMode(-1); },
                    [this]() { if (GM.IsValid()) GM->CycleCameraMode(1); });

                AddStepperSettingRow(TEXT("基础水平视野 (FOV)"), TEXT("驾驶镜头的基准广角范围"),
                    [this]() { return FString::Printf(TEXT("%d°"), GM.IsValid() ? GM->BaseFovDeg : 68); },
                    TEXT("调整驾驶镜头视场角（60°–82°）。较小值利于精确判断弯心，较大值速度感更强。"),
                    TEXT("默认：68°  ·  立即生效"),
                    [this]() { if (GM.IsValid()) GM->StepBaseFov(-2); },
                    [this]() { if (GM.IsValid()) GM->StepBaseFov(2); },
                    [this]() { return float((GM.IsValid() ? GM->BaseFovDeg : 68) - 60) / 22.0f; },
                    TAttribute<bool>::CreateLambda([this]() { return !GM.IsValid() || GM->BaseFovDeg > 60; }),
                    TAttribute<bool>::CreateLambda([this]() { return !GM.IsValid() || GM->BaseFovDeg < 82; }));

                AddToggleSettingRow(TEXT("高速动态视野"), TEXT("随车速提升平滑拓宽视野"),
                    [this]() { return (GM.IsValid() && GM->bDynamicFov) ? TEXT("开启") : TEXT("关闭"); },
                    TEXT("高速加速时平滑拓宽视野增强速度张力；若希望弯道距离感恒定，可关闭此项。"),
                    TEXT("默认：开启  ·  立即生效"),
                    [this]() { if (GM.IsValid()) GM->ToggleDynamicFov(); });

                AddToggleSettingRow(TEXT("速度显示单位"), TEXT("仪表盘与 HUD 车速单位"),
                    [this]() { return (GM.IsValid() && GM->bUseMph) ? TEXT("mph（英里/时）") : TEXT("km/h（公里/时）"); },
                    TEXT("切换右下角速度表的显示单位。"),
                    TEXT("默认：km/h  |  立即生效"),
                    [this]() { if (GM.IsValid()) { GM->bUseMph = !GM->bUseMph; GM->SendSimpleCommand(TEXT("toggle_unit")); } });
            }
        }

        void RebuildAiStudioWidgets()
        {
            if (!GM.IsValid()) return;
            if (GM->UiShotTab >= 0 && GM->UiShotTab <= 2)
            {
                bAiExpertLabMode = true;
                AiStudioTab = GM->UiShotTab;
            }
            else if (GM->UiShotTab == 9)
            {
                bAiExpertLabMode = false;
            }
            if (AiHeroPhotoHost.IsValid())
            {
                const FAiChallengeItem* SelCh = FindSelectedAiChallenge();
                const FString HeroId = SelCh ? SelCh->Id : SelectedAiChallengeId;
                if (!HeroId.IsEmpty() && HeroId != CachedAiHeroPhotoId)
                {
                    CachedAiHeroPhotoId = HeroId;
                    const FSlateBrush* HeroB = BrushOrWhite(AiChallengeThumbRel(HeroId));
                    AiHeroPhotoHost->SetContent(
                        SNew(SBox).Clipping(EWidgetClipping::ClipToBounds)
                        [
                            SNew(SScaleBox).Stretch(EStretch::ScaleToFill)
                            [ SNew(SImage).Image(HeroB).ColorAndOpacity(White) ]
                        ]);
                }
            }
            if (AiChallengesBox.IsValid())
            {
                FString ChKey = SelectedAiChallengeId + TEXT("|");
                for (const FAiChallengeItem& Ch : GM->AiChallenges)
                {
                    ChKey += FString::Printf(TEXT("%s:%d;"), *Ch.Id, Ch.bCleared ? 1 : 0);
                }
                if (ChKey != CachedAiChallengesKey)
                {
                    CachedAiChallengesKey = ChKey;
                    AiChallengesBox->ClearChildren();
                    const int32 TotalCh = GM->AiChallenges.Num();
                    for (int32 Row = 0; Row < (TotalCh + 1) / 2; ++Row)
                    {
                        TSharedRef<SHorizontalBox> RowBox = SNew(SHorizontalBox);
                        for (int32 Col = 0; Col < 2; ++Col)
                        {
                            const int32 Idx = Row * 2 + Col;
                            if (Idx >= TotalCh)
                            {
                                RowBox->AddSlot().FillWidth(1.0f)[ SNew(SSpacer) ];
                                continue;
                            }
                            const FAiChallengeItem& Ch = GM->AiChallenges[Idx];
                            const FString ChId = Ch.Id;
                            const bool bSel = (SelectedAiChallengeId == ChId);
                            const bool bCleared = Ch.bCleared;
                            const FSlateBrush* ThumbB = BrushOrWhite(AiChallengeThumbRel(ChId));
                            const FString GoalMetric = FString::Printf(TEXT("%.0fm / %.0fs"), Ch.TargetDistanceM, Ch.MaxSeconds);
                            const FString CardTitle = Ch.ShortTitle.IsEmpty() ? Ch.Title : Ch.ShortTitle;
                            const FString CardTag = AiChallengeShortTag(ChId);
                            RowBox->AddSlot().FillWidth(1.0f).Padding(Col == 0 ? FMargin(0.0f, 0.0f, 10.0f, 0.0f) : FMargin(0.0f))
                            [
                                SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").IsFocusable(false).ContentPadding(FMargin(0.0f))
                                .OnClicked_Lambda([this, ChId]()
                                {
                                    SelectedAiChallengeId = ChId;
                                    CachedAiChallengesKey.Reset();
                                    CachedAiHeroPhotoId.Reset();
                                    if (GM.IsValid()) GM->SendJsonCommand(TEXT("{\"op\":\"ui_cue\",\"name\":\"select\"}"));
                                    RebuildAiStudioWidgets();
                                    return FReply::Handled();
                                })
                                [
                                    SNew(SBorder)
                                    .BorderImage(bSel ? &Surfaces().CardActive : &Surfaces().CardIdle)
                                    .Padding(FMargin(3.0f))
                                    [
                                        SNew(SOverlay)
                                        // 满幅 1280x720 实景摄影底图（按比例满裁不拉伸）
                                        + SOverlay::Slot()
                                        [
                                            SNew(SBox).Clipping(EWidgetClipping::ClipToBounds)
                                            [
                                                SNew(SScaleBox).Stretch(EStretch::ScaleToFill)
                                                [
                                                    SNew(SImage)
                                                    .Image(ThumbB)
                                                    .ColorAndOpacity(bSel
                                                        ? FLinearColor(1.0f, 1.0f, 1.0f, 1.0f)
                                                        : FLinearColor(0.72f, 0.75f, 0.82f, 1.0f))
                                                ]
                                            ]
                                        ]
                                        // 顶部角标：左编号 + 右通关/选中状态
                                        + SOverlay::Slot().HAlign(HAlign_Fill).VAlign(VAlign_Top).Padding(FMargin(9.0f, 7.0f))
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                            [
                                                MakePillBadge(
                                                    FText::FromString(FString::Printf(TEXT("%02d"), Ch.Order)),
                                                    FLinearColor(0.01f, 0.014f, 0.022f, 0.80f),
                                                    bSel ? Amber : Soft,
                                                    10.5f, true)
                                            ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f)[ SNew(SSpacer) ]
                                            + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                            [
                                                bCleared
                                                    ? MakePillBadge(FText::FromString(TEXT("已通关")), FLinearColor(0.06f, 0.30f, 0.18f, 0.94f), Pine, 10.5f)
                                                    : (bSel
                                                        ? MakePillBadge(FText::FromString(TEXT("已选")), Amber, Ink, 10.5f)
                                                        : StaticCastSharedRef<SWidget>(SNew(SSpacer)))
                                            ]
                                        ]
                                        // 底部暗幕：简洁双行标题与目标指标（零长句堆砌）
                                        + SOverlay::Slot().HAlign(HAlign_Fill).VAlign(VAlign_Bottom)
                                        [
                                            SNew(SBorder)
                                            .BorderImage(WhiteBox())
                                            .BorderBackgroundColor(FLinearColor(0.008f, 0.012f, 0.020f, bSel ? 0.86f : 0.80f))
                                            .Padding(FMargin(11.0f, 6.0f))
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight()
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                                    [
                                                        SNew(STextBlock)
                                                        .OverflowPolicy(ETextOverflowPolicy::Ellipsis)
                                                        .Text(FText::FromString(CardTitle))
                                                        .Font(FontBold(15.0f))
                                                        .ColorAndOpacity(bSel ? Amber : White)
                                                    ]
                                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(6.0f, 0.0f, 0.0f, 0.0f))
                                                    [
                                                        SNew(STextBlock)
                                                        .Text(FText::FromString(GoalMetric))
                                                        .Font(FontDisplay(11.5f))
                                                        .ColorAndOpacity(bSel ? White : Soft)
                                                    ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 2.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .OverflowPolicy(ETextOverflowPolicy::Ellipsis)
                                                    .Text(FText::FromString(CardTag))
                                                    .Font(FontRegular(11.5f))
                                                    .ColorAndOpacity(Soft)
                                                ]
                                            ]
                                        ]
                                    ]
                                ]
                            ];
                        }
                        AiChallengesBox->AddSlot().FillHeight(1.0f).Padding(0.0f, 0.0f, 0.0f, Row < ((TotalCh + 1) / 2) - 1 ? 10.0f : 0.0f)[ RowBox ];
                    }
                }
            }
            const bool bOnAiTrainingScreen = GM->CurrentScreen == EAtelierScreen::AiTraining;
            if (bWasOnAiTrainingScreen && GM->CurrentScreen == EAtelierScreen::Home && !GM->IsAiTrainingBusy())
            {
                PushAiStudioPrefsToHost();
            }
            bWasOnAiTrainingScreen = bOnAiTrainingScreen;

            if (GM->bAiTrainingStateSynced && (!bAiPrefsHydrated || CachedSyncedDriverId != GM->AiTrainingDriverId))
            {
                bAiPrefsHydrated = true;
                if (GM->AiTrainingPreferredDuration == 30 || GM->AiTrainingPreferredDuration == 60 || GM->AiTrainingPreferredDuration == 180)
                    AiTrainingSeconds = GM->AiTrainingPreferredDuration;
                if (GM->AiTrainingTrafficCount == 0 || GM->AiTrainingTrafficCount == 6 || GM->AiTrainingTrafficCount == 12 || GM->AiTrainingTrafficCount == 18)
                    AiTrainingTraffic = GM->AiTrainingTrafficCount;
                AiTrainingRate = FMath::Clamp(GM->AiTrainingRate, 0, 2);
                AiTrainingExplore = FMath::Clamp(GM->AiTrainingExplore, 0, 2);
                if (GM->AiTrainingInitMode == TEXT("continue") || GM->AiTrainingInitMode == TEXT("scratch") || GM->AiTrainingInitMode == TEXT("pretrained"))
                    AiInitMode = GM->AiTrainingInitMode;
                bAiCurriculum = GM->bAiTrainingCurriculum;
                bAiUseDemos = GM->bAiTrainingUseDemos;
                CachedSyncedDriverId = GM->AiTrainingDriverId;
                if (!GM->AiTrainingScenarioId.IsEmpty()) AiScenarioId = GM->AiTrainingScenarioId;
                if (!GM->AiTrainingSurfaceId.IsEmpty()) AiSurfaceId = GM->AiTrainingSurfaceId;
                if (GM->AiTrainingAlgo == TEXT("ppo") || GM->AiTrainingAlgo == TEXT("es"))
                    AiAlgo = GM->AiTrainingAlgo;
                if (GM->AiTrainingHiddenDim == 32 || GM->AiTrainingHiddenDim == 64 || GM->AiTrainingHiddenDim == 96 || GM->AiTrainingHiddenDim == 128)
                    AiHiddenDim = GM->AiTrainingHiddenDim;
                if (!GM->AiTrainingRewardPreset.IsEmpty()) AiRewardPreset = GM->AiTrainingRewardPreset;
                for (int32 i = 0; i < 5; ++i) AiRewardWeights[i] = GM->AiTrainingRewardWeights[i];
            }
            if (AiRosterBox.IsValid())
            {
                FString RosterKey = GM->AiTrainingDriverId + TEXT("|") + GM->AiGhostOpponent + TEXT("|");
                for (const FAiDriverItem& D : GM->AiRoster)
                {
                    RosterKey += FString::Printf(TEXT("%s:%s:%d:%d:%.0f:%d:%s;"), *D.DriverId, *D.Name,
                        D.Generation, D.HiddenDim, D.BestDistanceM, D.TotalSteps, *D.LicenseTier);
                }
                if (RosterKey != CachedAiRosterKey)
                {
                    CachedAiRosterKey = RosterKey;
                    AiRosterBox->ClearChildren();
                    for (const FAiDriverItem& D : GM->AiRoster)
                    {
                        const FString Did = D.DriverId;
                        const bool bActive = (Did == GM->AiTrainingDriverId);
                        const FString StepsTxt = D.TotalSteps >= 1000
                            ? FString::Printf(TEXT("%.1fk 步"), D.TotalSteps / 1000.0f)
                            : FString::Printf(TEXT("%d 步"), D.TotalSteps);
                        const FString RosterTip = FString::Printf(
                            TEXT("车手档案：%s\n代数：Gen %d · 网络：%d维 · 算法：%s\n主练：%s / %s · 累计：%s\n最佳：%.0fm · 均速 %.1f km/h · 碰撞 %d\n驾照：%s (%.1f)"),
                            *D.Name, D.Generation, D.HiddenDim, *D.Algo.ToUpper(),
                            *AiScenarioShortName(D.ScenarioId), *AiSurfaceShortName(D.SurfaceId),
                            *StepsTxt,
                            D.BestDistanceM, D.BestSpeedKmh, D.BestCollisions,
                            *D.LicenseTier, D.LicenseScore);
                        const bool bIsGhostOpp = (GM->AiGhostOpponent == FString::Printf(TEXT("driver:%s"), *Did));
                        AiRosterBox->AddSlot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 5.0f)
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().FillWidth(1.0f)
                            [
                                SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                .ToolTip(MakeAtelierToolTip(*RosterTip))
                                .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                .OnClicked_Lambda([this, Did]()
                                {
                                    if (GM.IsValid())
                                    {
                                        GM->SendJsonCommand(FString::Printf(TEXT("{\"op\":\"select_ai_driver\",\"driver_id\":\"%s\"}"), *Did));
                                    }
                                    return FReply::Handled();
                                })
                                [
                                    SNew(SBorder)
                                    .BorderImage(bActive ? &Surfaces().CardActive : &Surfaces().CardIdle)
                                    .Padding(FMargin(10.0f, 6.0f))
                                    [
                                        SNew(SHorizontalBox)
                                        + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center).Padding(0.0f, 0.0f, 6.0f, 0.0f)
                                        [
                                            SNew(STextBlock)
                                            .Text(FText::FromString(FString::Printf(TEXT("%s  Gen %d · %d维  [%s]"), *D.Name, D.Generation, D.HiddenDim, *D.LicenseTier)))
                                            .Font(FontBold(12.0f)).ColorAndOpacity(bActive ? Amber : White)
                                            .OverflowPolicy(ETextOverflowPolicy::Ellipsis)
                                        ]
                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                        [
                                            SNew(STextBlock)
                                            .Text(FText::FromString(D.TotalSteps >= 1000
                                                ? FString::Printf(TEXT("%.0fm · %.1fk步"), D.BestDistanceM, D.TotalSteps / 1000.0f)
                                                : FString::Printf(TEXT("%.0fm · %d步"), D.BestDistanceM, D.TotalSteps)))
                                            .Font(FontRegular(11.5f)).ColorAndOpacity(Soft)
                                        ]
                                    ]
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth().Padding(4.0f, 0.0f, 0.0f, 0.0f)
                            [
                                SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                .Visibility(bActive ? EVisibility::Collapsed : EVisibility::Visible)
                                .ToolTip(MakeAtelierToolTip(TEXT("与当前车手进行 3 种子同场 PK，并将其设为上路试跑的 3D 对比幽灵对手。")))
                                .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                .OnClicked_Lambda([this, Did]()
                                {
                                    if (GM.IsValid())
                                    {
                                        GM->SendJsonCommand(FString::Printf(
                                            TEXT("{\"op\":\"run_ai_pk\",\"opponent\":\"driver:%s\",\"scenario_id\":\"%s\",\"surface_id\":\"%s\",\"traffic\":%d}"),
                                            *Did, *AiScenarioId, *AiSurfaceId, AiScenarioSupportsTraffic() ? AiTrainingTraffic : 0));
                                    }
                                    return FReply::Handled();
                                })
                                [
                                    SNew(SBorder).BorderImage(bIsGhostOpp ? &Surfaces().Primary : &Surfaces().Ghost).VAlign(VAlign_Center).Padding(FMargin(7.0f, 6.0f))
                                    [ SNew(STextBlock).Text(FText::FromString(bIsGhostOpp ? TEXT("对手") : TEXT("PK"))).Font(FontBold(11.5f)).ColorAndOpacity(bIsGhostOpp ? Ink : FLinearColor(0.45f, 0.88f, 0.92f)) ]
                                ]
                            ]
                            + SHorizontalBox::Slot().AutoWidth().Padding(4.0f, 0.0f, 0.0f, 0.0f)
                            [
                                SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy() && GM->AiRoster.Num() > 1; })
                                .OnClicked_Lambda([this, Did]()
                                {
                                    if (GM.IsValid())
                                    {
                                        GM->SendJsonCommand(FString::Printf(TEXT("{\"op\":\"delete_ai_driver\",\"driver_id\":\"%s\"}"), *Did));
                                    }
                                    return FReply::Handled();
                                })
                                [
                                    SNew(SBorder).BorderImage(&Surfaces().Ghost).VAlign(VAlign_Center).Padding(FMargin(8.0f, 6.0f))
                                    [ SNew(STextBlock).Text(FText::FromString(TEXT("删"))).Font(FontRegular(12.0f)).ColorAndOpacity(DarkSub) ]
                                ]
                            ]
                        ];
                    }
                }
            }
        }
    };
}

TSharedRef<SWidget> CreateCoastalAtelierHud(ACareerBridgeGameMode* GameMode)
{
    return SNew(SCoastalAtelierHud).GameMode(GameMode);
}

TSharedRef<SWidget> CreateCoastalAtelierScreens(ACareerBridgeGameMode* GameMode)
{
    return SNew(SCoastalAtelierScreens).GameMode(GameMode);
}

TSharedRef<SWidget> CreateCoastalShaderPrewarm(ACareerBridgeGameMode* GameMode)
{
    using namespace AtelierTheme;
    const TWeakObjectPtr<ACareerBridgeGameMode> WeakMode(GameMode);
    const FLinearColor Background = FLinearColor::FromSRGBColor(FColor(24, 20, 19));
    const FLinearColor Primary = FLinearColor::FromSRGBColor(FColor(247, 239, 224));
    const FLinearColor Secondary = FLinearColor::FromSRGBColor(FColor(177, 163, 148));
    const FLinearColor Accent = FLinearColor::FromSRGBColor(FColor(255, 188, 80));
    FSlateFontInfo WordmarkFont = FontBold(27.0f);
    WordmarkFont.LetterSpacing = 85;
    static const FProgressBarStyle BarStyle = FProgressBarStyle()
        .SetBackgroundImage(FSlateColorBrush(FLinearColor::FromSRGBColor(FColor(62, 47, 34))))
        .SetFillImage(FSlateColorBrush(FLinearColor::White));
    const auto Progress = [WeakMode]()
    {
        if (const ACareerBridgeGameMode* Mode = WeakMode.Get(); Mode && Mode->GetShaderPrewarmTotal() > 0)
        {
            return float(Mode->GetShaderPrewarmCompleted()) / float(Mode->GetShaderPrewarmTotal());
        }
        return 0.0f;
    };

    return SNew(SBorder)
        .BorderImage(WhiteBox())
        .BorderBackgroundColor(Background)
        .Padding(FMargin(32.0f, 22.0f))
        .HAlign(HAlign_Center)
        .VAlign(VAlign_Center)
        [
            SNew(SScaleBox)
            .Stretch(EStretch::ScaleToFit)
            .StretchDirection(EStretchDirection::DownOnly)
            [
                SNew(SBox).WidthOverride(1150.0f)
                [
                    SNew(SVerticalBox)
                    + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 32.0f)
                    [
                        SNew(STextBlock).Text(FText::FromString(TEXT("COASTAL DRIVE")))
                        .Font(WordmarkFont).ColorAndOpacity(Accent)
                    ]
                    + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 14.0f)
                    [
                        SNew(STextBlock).Text(NSLOCTEXT("CoastalPrewarm", "Title", "正在准备画面资源"))
                        .Font(FontBold(52.0f)).ColorAndOpacity(Primary)
                    ]
                    + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 52.0f)
                    [
                        SNew(STextBlock).Text(NSLOCTEXT("CoastalPrewarm", "Description",
                            "首次启动将预处理场景光影与材质，完成后自动保存，后续启动将直接进入。"))
                        .Font(FontRegular(22.0f)).ColorAndOpacity(Secondary)
                    ]
                    + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 16.0f)
                    [
                        SNew(SHorizontalBox)
                        + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                        [
                            SNew(STextBlock).Text_Lambda([WeakMode]()
                            {
                                const ACareerBridgeGameMode* Mode = WeakMode.Get();
                                return Mode ? Mode->GetShaderPrewarmStageText() : FText::GetEmpty();
                            })
                            .Font(FontBold(24.0f)).ColorAndOpacity(Accent)
                        ]
                        + SHorizontalBox::Slot().AutoWidth()
                        [
                            SNew(STextBlock).Text_Lambda([Progress]()
                            {
                                return FText::FromString(FString::Printf(TEXT("%d%%"), FMath::FloorToInt(100.0f * Progress())));
                            })
                            .Font(FontBold(31.0f)).ColorAndOpacity(Accent)
                        ]
                    ]
                    + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 12.0f)
                    [
                        SNew(SBox).HeightOverride(12.0f)
                        [
                            SNew(SProgressBar)
                            .Style(&BarStyle)
                            .BorderPadding(FVector2D::ZeroVector)
                            .FillColorAndOpacity(Accent)
                            .Percent_Lambda([Progress]() -> TOptional<float> { return Progress(); })
                        ]
                    ]
                    + SVerticalBox::Slot().AutoHeight().HAlign(HAlign_Right)
                    [
                        SNew(STextBlock).Text_Lambda([WeakMode]()
                        {
                            if (const ACareerBridgeGameMode* Mode = WeakMode.Get())
                            {
                                return FText::FromString(FString::Printf(TEXT("%u / %u"),
                                    Mode->GetShaderPrewarmCompleted(), Mode->GetShaderPrewarmTotal()));
                            }
                            return FText::GetEmpty();
                        })
                        .Font(FontRegular(21.0f)).ColorAndOpacity(Secondary)
                    ]
                ]
            ]
        ];
}
