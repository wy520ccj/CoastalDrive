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
                const float X = 6.0f + (Width - 6.0f) * I / FMath::Max(8, Count - 1);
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
                Line(Layer + 3, { Point - FVector2f(2.5f, 0.0f), Point + FVector2f(2.5f, 0.0f) },
                    bBest ? Amber : Curve, bBest ? 4.5f : 3.0f);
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
                                        if (GM->RunMode == TEXT("endless"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("%s · %s"),
                                                GM->bAiTrainingTrial ? TEXT("训练试跑") : TEXT("无限高速"), *GM->ActiveMapName));
                                        }
                                        if (GM->RunMode == TEXT("distance_challenge"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("5 公里挑战 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->RunMode == TEXT("free_drive"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("自由驾驶 · %s"), *GM->ActiveMapName));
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
                                            return FText::FromString(FString::Printf(TEXT("%d 辆车 · 碰撞 %d 次 · 转向或刹车接管"),
                                                GM->AiTrainingTrafficCount, GM->EndlessCollisions));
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
                    [ SNew(SCoastalMinimap).GameMode(GM) ]
                ]

                // 3) 左下角：弯道提示与键帽
                + SOverlay::Slot().HAlign(HAlign_Left).VAlign(VAlign_Bottom).Padding(FMargin(34.0f, 0.0f, 0.0f, 28.0f))
                [
                    SAssignNew(Hints, SBorder).BorderImage(&Surfaces().HudPanel).Padding(FMargin(12.0f, 10.0f, 22.0f, 10.0f))
                    .Visibility_Lambda([this]()
                    {
                        return GM.IsValid() && GM->HudHintsOpacity > 0.0f
                            ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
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
                                    TEXT("C 视角（%s）   V 后视   R %s   Q/E 倒/进挡   N 电台   M 静音   H 提示"), *CamLbl, Reset));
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

                // 3c) 左上角下方：AI 自动驾驶 / 示范采集 / DAgger 救车状态胶囊
                + SOverlay::Slot().HAlign(HAlign_Left).VAlign(VAlign_Top).Padding(FMargin(34.0f, 114.0f, 0.0f, 0.0f))
                [
                    SNew(SBorder)
                    .Visibility_Lambda([this]()
                    {
                        if (!GM.IsValid()) return EVisibility::Collapsed;
                        const bool bShow = (GM->bAiDrivingEnabled && !GM->bAiTrainingTrial)
                            || GM->bAiDemoRecording || GM->bAiDaggerCapturing;
                        return bShow ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    .BorderImage(&Surfaces().HudPill)
                    .BorderBackgroundColor_Lambda([this]() -> FSlateColor
                    {
                        if (GM.IsValid() && (GM->bAiDemoRecording || GM->bAiDaggerCapturing))
                        {
                            return FLinearColor(0.56f, 0.28f, 0.05f, 0.92f);
                        }
                        return FLinearColor(0.06f, 0.36f, 0.44f, 0.90f);
                    })
                    .Padding(FMargin(14.0f, 7.0f))
                    [
                        SNew(STextBlock)
                        .Text_Lambda([this]()
                        {
                            if (!GM.IsValid()) return FText::GetEmpty();
                            if (GM->bAiDaggerCapturing)
                            {
                                return FText::FromString(FString::Printf(
                                    TEXT("DAgger 救车纠错采集中（已录 %d 帧）  [保持正常驾驶 5 秒自动回工坊]"),
                                    GM->AiXray.DaggerFrames));
                            }
                            if (GM->bAiDemoRecording)
                            {
                                return FText::FromString(FString::Printf(
                                    TEXT("人工示范录制中（已录 %d 帧）  [开完按 Esc 返回工坊供 AI 学习]"),
                                    GM->AiXray.DaggerFrames));
                            }
                            const FString Lbl = GM->AiStatusLabel.IsEmpty() ? TEXT("AI自动驾驶") : GM->AiStatusLabel;
                            return FText::FromString(FString::Printf(TEXT("%s   [T 关闭 | Y 透视 | 转向或刹车随时接管]"), *Lbl));
                        })
                        .Font(FReg16)
                        .ColorAndOpacity(FLinearColor(0.84f, 0.98f, 1.0f, 1.0f))
                    ]
                ]

                // 3d) 右中侧：AI 脑内透视（X-Ray）实时感知、神经网络出力与单步奖励拆分
                + SOverlay::Slot().HAlign(HAlign_Right).VAlign(VAlign_Center).Padding(FMargin(0.0f, 96.0f, 34.0f, 0.0f))
                [
                    SNew(SBox).WidthOverride(252.0f)
                    .Visibility_Lambda([this]()
                    {
                        return (GM.IsValid() && GM->RacePhaseCode == 2 && GM->AiXray.bActive)
                            ? EVisibility::HitTestInvisible : EVisibility::Collapsed;
                    })
                    [
                        SNew(SBorder).BorderImage(&Surfaces().HudPanel).Padding(FMargin(12.0f, 10.0f))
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
                                + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                [
                                    SNew(STextBlock)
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
                                        TEXT("奖励 速%+.2f 安%+.2f 道%+.2f 顺%+.2f 超%+.2f"),
                                        GM->AiXray.RewardTerms[0], GM->AiXray.RewardTerms[1],
                                        GM->AiXray.RewardTerms[2], GM->AiXray.RewardTerms[3],
                                        GM->AiXray.RewardTerms[4]));
                                })
                                .Font(FReg12).ColorAndOpacity(FLinearColor(0.76f, 0.90f, 0.95f))
                            ]
                            + SVerticalBox::Slot().AutoHeight()
                            [
                                SNew(STextBlock)
                                .Text_Lambda([this]()
                                {
                                    if (!GM.IsValid()) return FText::GetEmpty();
                                    if (GM->AiXray.ModeFlag == 2)
                                    {
                                        return FText::FromString(FString::Printf(TEXT("已采集 %d 帧示范 | Esc 返回工坊"), GM->AiXray.DaggerFrames));
                                    }
                                    return FText::FromString(TEXT("按 Y 隐藏透视 | 转向或刹车随时接管示教"));
                                })
                                .Font(FReg12).ColorAndOpacity(DarkSub)
                            ]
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
        FString CachedAiRosterKey;
        int32 AiStudioTab = 0;
        int32 AiChartMetric = 0;
        FString AiScenarioId = TEXT("expressway-amber");
        FString AiSurfaceId = TEXT("dry");
        int32 AiTrainingSeconds = 60;
        int32 AiTrainingTraffic = 6;
        int32 AiTrainingRate = 1;
        int32 AiTrainingExplore = 1;
        FString AiAlgo = TEXT("ppo");
        int32 AiHiddenDim = 64;
        FString AiInitMode = TEXT("continue");
        bool bAiCurriculum = false;
        bool bAiUseDemos = false;
        FString AiRewardPreset = TEXT("balanced");
        float AiRewardWeights[5] = { 1.0f, 1.0f, 1.0f, 1.0f, 1.0f };

        bool AiScenarioSupportsTraffic() const
        {
            return AiScenarioId == TEXT("expressway-amber")
                || AiScenarioId == TEXT("expressway-morning")
                || AiScenarioId == TEXT("adversarial-amber");
        }

        FString AiScenarioDesc() const
        {
            if (AiScenarioId == TEXT("expressway-morning")) return TEXT("三车道直道高速：演练高密度车流穿插与高速跟驰。");
            if (AiScenarioId == TEXT("coast-club")) return TEXT("900 米滨海悬崖连续 S 弯：专注弯前制动与流畅重心转移。");
            if (AiScenarioId == TEXT("ridge-club")) return TEXT("1000 米盘山起伏双回头弯：考验下坡重刹与大曲率控车。");
            if (AiScenarioId == TEXT("coastal-loop")) return TEXT("1.35 公里闭合海岛赛道：检验整圈节奏、走线与连续稳态。");
            if (AiScenarioId == TEXT("adversarial-amber")) return TEXT("突发险情高速：注入前车急刹、临道加塞与双闪故障占道。");
            return TEXT("三车道起伏弯坡高速：综合考验高速巡航、弯道控速与变道超车。");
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

        TSharedRef<SWidget> TrainingOptions(const TCHAR* Label, int32& Setting,
            const TCHAR* A, int32 AV, const TCHAR* B, int32 BV, const TCHAR* C, int32 CV)
        {
            const auto Choice = [this, &Setting](const TCHAR* Name, int32 Value)
            {
                return SNew(SButton)
                    .ButtonStyle(FCoreStyle::Get(), "NoBorder")
                    .ContentPadding(FMargin(0.0f))
                    .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                    .OnClicked_Lambda([&Setting, Value]() { Setting = Value; return FReply::Handled(); })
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
                [ SNew(STextBlock).Text(FText::FromString(Label)).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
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
                .OnClicked_Lambda([&Target, ValStr, Extra]()
                {
                    Target = ValStr;
                    if (Extra) Extra();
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
                    SNew(SBox).WidthOverride(74.0f)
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
                    SNew(SBox).WidthOverride(44.0f).HAlign(HAlign_Right)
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
            const TCHAR* Prefix = Status == TEXT("running") ? TEXT("训练中")
                : Status == TEXT("stopping") ? TEXT("正在停止")
                : Status == TEXT("stopped") ? TEXT("已停止") : TEXT("训练结束");
            const int32 S = GM->AiTrainingElapsed;
            const int32 D = GM->AiTrainingDuration;
            return FText::FromString(FString::Printf(TEXT("%s  %02d:%02d / %02d:%02d"), Prefix, S / 60, S % 60, D / 60, D % 60));
        }

        TSharedRef<SWidget> BuildAiTrainingScreen()
        {
            const auto Header = [](const TCHAR* Text, float Size)
            {
                return SNew(STextBlock).Text(FText::FromString(Text)).Font(FontBold(Size)).ColorAndOpacity(White);
            };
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
                    if (AiChartMetric == 1) return FText::FromString(FString::Printf(TEXT("%.0f"), V));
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
                    .OnClicked_Lambda([this, Val]() { AiTrainingTraffic = Val; return FReply::Handled(); })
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

            return SNew(SOverlay)
                .Visibility_Lambda([this]()
                {
                    return GM.IsValid() && GM->RacePhaseCode == 0 && GM->CurrentScreen == EAtelierScreen::AiTraining
                        ? EVisibility::Visible : EVisibility::Collapsed;
                })
                + SOverlay::Slot()
                [ SNew(SBorder).BorderImage(WhiteBox()).BorderBackgroundColor(FLinearColor(0.005f, 0.008f, 0.012f, 0.78f)) ]
                + SOverlay::Slot().HAlign(HAlign_Fill).VAlign(VAlign_Fill).Padding(26.0f, 18.0f)
                [
                    SNew(SScaleBox).Stretch(EStretch::ScaleToFit)
                    [
                        SNew(SBox).WidthOverride(1240.0f).HeightOverride(680.0f)
                        [
                            SNew(SBorder).BorderImage(WhiteBox())
                            .BorderBackgroundColor(FLinearColor::FromSRGBColor(FColor(21, 25, 31)))
                            .Padding(FMargin(22.0f, 14.0f))
                            [
                                SNew(SVerticalBox)
                                // 顶栏：主页返回 | 标题 | 当前车手与执照 | 当前车辆与底盘控制器
                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)
                                [
                                    SNew(SHorizontalBox)
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.0f, 0.0f, 16.0f, 0.0f)
                                    [ MakeTopNavTab(TEXT("‹ 主页"), false, [this]() { if (GM.IsValid()) GM->NavigateTo(EAtelierScreen::Home); }) ]
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0.0f, 0.0f, 18.0f, 0.0f)
                                    [ Header(TEXT("AI 训练工坊"), 26.0f) ]
                                    + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                    [
                                        SNew(STextBlock)
                                        .Text_Lambda([this]()
                                        {
                                            if (!GM.IsValid()) return FText::GetEmpty();
                                            return FText::FromString(FString::Printf(
                                                TEXT("当前车手：%s  Gen %d  |  执照：%s (%.0f分)"),
                                                *GM->AiTrainingDriverName, GM->AiTrainingGeneration,
                                                *GM->AiTrainingLicenseTier, GM->AiTrainingLicenseScore));
                                        })
                                        .Font(FontBold(14.5f)).ColorAndOpacity(Amber)
                                    ]
                                    + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                    [
                                        SNew(STextBlock)
                                        .Text_Lambda([this]()
                                        {
                                            if (!GM.IsValid()) return FText::GetEmpty();
                                            return FText::FromString(FString::Printf(TEXT("%s  |  %s"),
                                                *GM->ActiveCarName, *GM->VehicleControllerMode));
                                        })
                                        .Font(FontRegular(14.5f)).ColorAndOpacity(Soft)
                                    ]
                                ]
                                + SVerticalBox::Slot().AutoHeight()[ Rule() ]
                                + SVerticalBox::Slot().FillHeight(1.0f).Padding(0.0f, 12.0f, 0.0f, 0.0f)
                                [
                                    SNew(SHorizontalBox)
                                    // 左栏 (39%)：三页签显性调参控制台 + 底部主按钮
                                    + SHorizontalBox::Slot().FillWidth(0.39f).Padding(0.0f, 0.0f, 18.0f, 0.0f)
                                    [
                                        SNew(SVerticalBox)
                                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ StudioTabBtn(TEXT("1 场景课程"), 0) ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ StudioTabBtn(TEXT("2 奖励示教"), 1) ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f)[ StudioTabBtn(TEXT("3 算法车手"), 2) ]
                                        ]
                                        + SVerticalBox::Slot().FillHeight(1.0f)
                                        [
                                            SNew(SWidgetSwitcher)
                                            .WidgetIndex_Lambda([this]() { return AiStudioTab; })
                                            // Tab 0：场景与物理工况
                                            + SWidgetSwitcher::Slot()
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 5.0f)
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("训练场景（全地图与对抗险情）"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 4.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("暮金高速"), AiScenarioId, TEXT("expressway-amber")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("晴晨高速"), AiScenarioId, TEXT("expressway-morning")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ MakeStrChoiceBtn(TEXT("沿海 S 弯"), AiScenarioId, TEXT("coast-club")) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 5.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("山脊急弯"), AiScenarioId, TEXT("ridge-club")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("环岛赛道"), AiScenarioId, TEXT("coastal-loop")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ MakeStrChoiceBtn(TEXT("突发险情"), AiScenarioId, TEXT("adversarial-amber")) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)
                                                [
                                                    SNew(STextBlock).Text_Lambda([this]() { return FText::FromString(AiScenarioDesc()); })
                                                    .Font(FontRegular(12.0f)).ColorAndOpacity(FLinearColor(0.68f, 0.80f, 0.88f))
                                                    .AutoWrapText(true)
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 5.0f)
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("路面附着与横风"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("干爽 μ1.0"), AiSurfaceId, TEXT("dry")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("湿滑 μ0.68"), AiSurfaceId, TEXT("wet")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ MakeStrChoiceBtn(TEXT("暴雨 μ0.45"), AiSurfaceId, TEXT("storm")) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 5.0f)
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("车流密度"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ TrafficBtn(TEXT("无车"), 0) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ TrafficBtn(TEXT("6 辆"), 6) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ TrafficBtn(TEXT("12 辆"), 12) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ TrafficBtn(TEXT("18 辆"), 18) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 10.0f)
                                                [ TrainingOptions(TEXT("单轮训练时长"), AiTrainingSeconds, TEXT("30 秒"), 30, TEXT("1 分钟"), 60, TEXT("3 分钟"), 180) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 5.0f)
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("起点与课程模式"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("续训当前"), AiInitMode, TEXT("continue")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("从零进化"), AiInitMode, TEXT("scratch")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ MakeStrChoiceBtn(TEXT("预训练基线"), AiInitMode, TEXT("pretrained")) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight()
                                                [
                                                    SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                    .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                    .OnClicked_Lambda([this]() { bAiCurriculum = !bAiCurriculum; return FReply::Handled(); })
                                                    [
                                                        SNew(SBorder)
                                                        .BorderImage_Lambda([this]() { return bAiCurriculum ? &Surfaces().Primary : &Surfaces().Ghost; })
                                                        .HAlign(HAlign_Center).Padding(FMargin(6.0f, 7.0f))
                                                        [
                                                            SNew(STextBlock).Font(FontBold(13.0f))
                                                            .Text_Lambda([this]() { return FText::FromString(bAiCurriculum ? TEXT("自动科目晋级：已开启（科目一至科目五）") : TEXT("自动科目晋级：关闭（单图专训）")); })
                                                            .ColorAndOpacity_Lambda([this]() -> FSlateColor { return bAiCurriculum ? Ink : White; })
                                                        ]
                                                    ]
                                                ]
                                            ]
                                            // Tab 1：奖励塑形与人机示教
                                            + SWidgetSwitcher::Slot()
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 5.0f)
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("驾驶风格预设"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 12.0f)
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
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("奖励函数塑形权重（实时影响 AI 性格）"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)[ MakeRewardSliderRow(TEXT("速度渴望"), 0, 0.2f, 2.0f) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)[ MakeRewardSliderRow(TEXT("安全洁癖"), 1, 0.2f, 2.5f) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)[ MakeRewardSliderRow(TEXT("车道纪律"), 2, 0.0f, 2.0f) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)[ MakeRewardSliderRow(TEXT("舒适平顺"), 3, 0.0f, 2.0f) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 14.0f)[ MakeRewardSliderRow(TEXT("超车激励"), 4, 0.0f, 2.0f) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)[ Rule() ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        const int32 D = GM.IsValid() ? GM->AiTrainingDemoCount : 0;
                                                        const int32 G = GM.IsValid() ? GM->AiTrainingDaggerCount : 0;
                                                        return FText::FromString(FString::Printf(TEXT("人机共训样本库：示范 %d 帧  /  救车纠错 %d 帧"), D, G));
                                                    })
                                                    .Font(FontBold(13.0f)).ColorAndOpacity(White)
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 6.0f)
                                                [
                                                    SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                    .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                    .OnClicked_Lambda([this]() { bAiUseDemos = !bAiUseDemos; return FReply::Handled(); })
                                                    [
                                                        SNew(SBorder)
                                                        .BorderImage_Lambda([this]() { return bAiUseDemos ? &Surfaces().Primary : &Surfaces().Ghost; })
                                                        .HAlign(HAlign_Center).Padding(FMargin(6.0f, 7.0f))
                                                        [
                                                            SNew(STextBlock).Font(FontBold(13.0f))
                                                            .Text_Lambda([this]() { return FText::FromString(bAiUseDemos ? TEXT("训练前先模仿人工示范（BC 热启动）：开启") : TEXT("训练前先模仿人工示范（BC 热启动）：关闭")); })
                                                            .ColorAndOpacity_Lambda([this]() -> FSlateColor { return bAiUseDemos ? Ink : White; })
                                                        ]
                                                    ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight()
                                                [
                                                    SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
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
                                                        [ SNew(STextBlock).Text(FText::FromString(TEXT("清空样本库"))).Font(FontRegular(12.5f)).ColorAndOpacity(DarkSub) ]
                                                    ]
                                                ]
                                            ]
                                            // Tab 2：算法超参与 AI 车手名册
                                            + SWidgetSwitcher::Slot()
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 5.0f)
                                                [ SNew(STextBlock).Text(FText::FromString(TEXT("强化学习算法"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 4.0f, 0.0f)[ MakeStrChoiceBtn(TEXT("PPO 策略梯度"), AiAlgo, TEXT("ppo")) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)[ MakeStrChoiceBtn(TEXT("ES 演化策略"), AiAlgo, TEXT("es")) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)
                                                [ TrainingOptions(TEXT("神经网络规模（隐藏层宽度）"), AiHiddenDim, TEXT("32 轻量"), 32, TEXT("64 标准"), 64, TEXT("128 深脑"), 128) ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 6.0f, 0.0f)
                                                    [ TrainingOptions(TEXT("学习率"), AiTrainingRate, TEXT("低"), 0, TEXT("中"), 1, TEXT("高"), 2) ]
                                                    + SHorizontalBox::Slot().FillWidth(1.0f)
                                                    [ TrainingOptions(TEXT("探索强度"), AiTrainingExplore, TEXT("稳"), 0, TEXT("中"), 1, TEXT("狂"), 2) ]
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 2.0f, 0.0f, 5.0f)
                                                [
                                                    SNew(SHorizontalBox)
                                                    + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                                    [ SNew(STextBlock).Text(FText::FromString(TEXT("AI 车手名册（点击切换）"))).Font(FontBold(13.5f)).ColorAndOpacity(White) ]
                                                    + SHorizontalBox::Slot().AutoWidth().Padding(0.0f, 0.0f, 4.0f, 0.0f)
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                        .OnClicked_Lambda([this]() { if (GM.IsValid()) GM->SendSimpleCommand(TEXT("clone_ai_driver")); return FReply::Handled(); })
                                                        [
                                                            SNew(SBorder).BorderImage(&Surfaces().Ghost).Padding(FMargin(8.0f, 4.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("克隆分支"))).Font(FontBold(12.0f)).ColorAndOpacity(Amber) ]
                                                        ]
                                                    ]
                                                    + SHorizontalBox::Slot().AutoWidth()
                                                    [
                                                        SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
                                                        .IsEnabled_Lambda([this]() { return GM.IsValid() && !GM->IsAiTrainingBusy(); })
                                                        .OnClicked_Lambda([this]() { if (GM.IsValid()) GM->SendSimpleCommand(TEXT("export_ai_driver")); return FReply::Handled(); })
                                                        [
                                                            SNew(SBorder).BorderImage(&Surfaces().Ghost).Padding(FMargin(8.0f, 4.0f))
                                                            [ SNew(STextBlock).Text(FText::FromString(TEXT("导出权重"))).Font(FontRegular(12.0f)).ColorAndOpacity(White) ]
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
                                    // 右栏 (61%)：实时演化遥测、失败归因、五维能力与五大实战出口
                                    + SHorizontalBox::Slot().FillWidth(0.61f).Padding(18.0f, 0.0f, 0.0f, 0.0f)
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
                                                    return FText::FromString(FString::Printf(
                                                        TEXT("%s  |  %d 步/秒  (%.1fk 步)"),
                                                        *Stage, GM->AiTrainingStepsPerSec, GM->AiTrainingTotalSteps / 1000.0f));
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
                                            + SHorizontalBox::Slot().AutoWidth().Padding(0.0f, 0.0f, 5.0f, 0.0f)[ MetricTabBtn(TEXT("里程 m"), 0) ]
                                            + SHorizontalBox::Slot().AutoWidth().Padding(0.0f, 0.0f, 5.0f, 0.0f)[ MetricTabBtn(TEXT("均速 km/h"), 1) ]
                                            + SHorizontalBox::Slot().AutoWidth().Padding(0.0f, 0.0f, 5.0f, 0.0f)[ MetricTabBtn(TEXT("零撞率 %"), 2) ]
                                            + SHorizontalBox::Slot().AutoWidth()[ MetricTabBtn(TEXT("综合奖励"), 3) ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f).HAlign(HAlign_Right).VAlign(VAlign_Center)
                                            [
                                                SNew(STextBlock)
                                                .Text_Lambda([this]()
                                                { return FText::FromString(FString::Printf(TEXT("实线本轮 | 虚线起始 | 已评估 %d 次"), GM.IsValid() ? GM->AiTrainingUpdates : 0)); })
                                                .Font(FontRegular(12.0f)).ColorAndOpacity(DarkSub)
                                            ]
                                        ]
                                        + SVerticalBox::Slot().FillHeight(1.0f).Padding(0.0f, 2.0f, 0.0f, 8.0f)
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
                                        // 失败归因 + 智能诊断建议
                                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)
                                        [
                                            SNew(SBorder).BorderImage(WhiteBox())
                                            .BorderBackgroundColor(FLinearColor::FromSRGBColor(FColor(28, 34, 42)))
                                            .Padding(FMargin(12.0f, 8.0f))
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 4.0f)
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        if (!GM.IsValid()) return FText::GetEmpty();
                                                        const int32 Total = GM->AiFailCollision + GM->AiFailOffroad + GM->AiFailStalled + GM->AiFailFinished + GM->AiFailTimeLimit;
                                                        if (Total <= 0) return FText::FromString(TEXT("回合归因统计：等待采样中"));
                                                        return FText::FromString(FString::Printf(
                                                            TEXT("回合归因（%d 回合）：碰撞 %d  |  冲出 %d  |  停滞 %d  |  安全完成 %d"),
                                                            Total, GM->AiFailCollision, GM->AiFailOffroad, GM->AiFailStalled,
                                                            GM->AiFailFinished + GM->AiFailTimeLimit));
                                                    })
                                                    .Font(FontBold(12.5f)).ColorAndOpacity(Soft)
                                                ]
                                                + SVerticalBox::Slot().AutoHeight()
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        return FText::FromString(GM.IsValid() && !GM->AiTrainingAdvice.IsEmpty()
                                                            ? FString::Printf(TEXT("诊断建议：%s"), *GM->AiTrainingAdvice)
                                                            : TEXT("诊断建议：选择场景与奖励偏好开始训练，支持从零进化与人机共训。"));
                                                    })
                                                    .Font(FontRegular(12.5f)).ColorAndOpacity(Amber).AutoWrapText(true)
                                                ]
                                            ]
                                        ]
                                        // 成绩摘要 + 五维能力雷达条
                                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 8.0f)
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().FillWidth(0.52f).VAlign(VAlign_Center).Padding(0.0f, 0.0f, 12.0f, 0.0f)
                                            [
                                                SNew(SVerticalBox)
                                                + SVerticalBox::Slot().AutoHeight()
                                                [
                                                    SNew(STextBlock).Text_Lambda([this]()
                                                    {
                                                        if (!GM.IsValid() || GM->AiTrainingBestM < 0.0)
                                                            return FText::FromString(TEXT("起始 —  |  最佳 —  |  碰撞 —"));
                                                        const double Base = GM->AiTrainingBaselineM >= 0.0 ? GM->AiTrainingBaselineM : GM->AiTrainingBestM;
                                                        return FText::FromString(FString::Printf(TEXT("起始 %.0fm  |  最佳 %.0fm (%+.0f)  |  碰撞 %d"),
                                                            Base, GM->AiTrainingBestM, GM->AiTrainingBestM - Base, GM->AiTrainingCollisions));
                                                    }).Font(FontBold(14.5f)).ColorAndOpacity(White)
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 4.0f, 0.0f, 0.0f)
                                                [
                                                    SNew(STextBlock).Text_Lambda([this]()
                                                    {
                                                        if (!GM.IsValid() || GM->AiTrainingBestSpeedKmh < 0.0)
                                                            return FText::FromString(TEXT("最佳均速 —  |  超车 —"));
                                                        return FText::FromString(FString::Printf(TEXT("均速 %.1f km/h  |  超车 %d 次  |  安全 %.0f%%"),
                                                            GM->AiTrainingBestSpeedKmh, GM->AiTrainingOvertakes,
                                                            GM->AiTrainingBestSafetyPct >= 0.0 ? GM->AiTrainingBestSafetyPct : 0.0));
                                                    }).Font(FontRegular(13.0f)).ColorAndOpacity(Soft)
                                                ]
                                            ]
                                            + SHorizontalBox::Slot().FillWidth(0.48f).VAlign(VAlign_Center)
                                            [
                                                SNew(SHorizontalBox)
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 6.0f, 0.0f)[ RadarChip(TEXT("速度"), 0) ]
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 6.0f, 0.0f)[ RadarChip(TEXT("安全"), 1) ]
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 6.0f, 0.0f)[ RadarChip(TEXT("平顺"), 2) ]
                                                + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 6.0f, 0.0f)[ RadarChip(TEXT("超车"), 3) ]
                                                + SHorizontalBox::Slot().FillWidth(1.0f)[ RadarChip(TEXT("湿滑"), 4) ]
                                            ]
                                        ]
                                        + SVerticalBox::Slot().AutoHeight()[ Rule() ]
                                        // 反馈提示 + 五大实战/科研动作按钮
                                        + SVerticalBox::Slot().AutoHeight().Padding(0.0f, 8.0f, 0.0f, 6.0f)
                                        [
                                            SNew(STextBlock).Text_Lambda([this]()
                                            { return FText::FromString(GM.IsValid() ? GM->AiTrainingResult : FString()); })
                                            .Font(FontRegular(13.0f)).ColorAndOpacity(FLinearColor(0.95f, 0.84f, 0.56f))
                                        ]
                                        + SVerticalBox::Slot().AutoHeight()
                                        [
                                            SNew(SHorizontalBox)
                                            + SHorizontalBox::Slot().FillWidth(1.2f).Padding(0.0f, 0.0f, 6.0f, 0.0f)
                                            [
                                                MakeAtelierButton(FText::FromString(TEXT("试跑最佳")), true, [this]()
                                                {
                                                    if (GM.IsValid()) GM->LaunchAiTrialOnScenario(AiScenarioId, AiSurfaceId);
                                                    return FReply::Handled();
                                                }, TEXT(""), 40.0f, TAttribute<bool>::CreateLambda([this]()
                                                { return GM.IsValid() && GM->AiTrainingBestM >= 0.0 && !GM->IsAiTrainingBusy(); }))
                                            ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 6.0f, 0.0f)
                                            [
                                                MakeAtelierButton(FText::FromString(TEXT("录制示范")), false, [this]()
                                                {
                                                    if (GM.IsValid()) GM->LaunchAiDemoRecord(AiScenarioId, AiSurfaceId, AiScenarioSupportsTraffic() ? AiTrainingTraffic : 0);
                                                    return FReply::Handled();
                                                }, TEXT(""), 40.0f, TAttribute<bool>::CreateLambda([this]()
                                                { return GM.IsValid() && GM->bBridgeConnected && !GM->IsAiTrainingBusy(); }))
                                            ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 6.0f, 0.0f)
                                            [
                                                MakeAtelierButton(FText::FromString(TEXT("消化纠错")), false, [this]()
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
                                                        && (GM->AiTrainingDemoCount + GM->AiTrainingDaggerCount) >= 8;
                                                }))
                                            ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f).Padding(0.0f, 0.0f, 6.0f, 0.0f)
                                            [
                                                MakeAtelierButton(FText::FromString(TEXT("执照盲测")), false, [this]()
                                                {
                                                    if (GM.IsValid()) GM->SendSimpleCommand(TEXT("run_ai_license"));
                                                    return FReply::Handled();
                                                }, TEXT(""), 40.0f, TAttribute<bool>::CreateLambda([this]()
                                                { return GM.IsValid() && GM->bBridgeConnected && !GM->IsAiTrainingBusy(); }))
                                            ]
                                            + SHorizontalBox::Slot().FillWidth(1.0f)
                                            [
                                                MakeAtelierButton(FText::FromString(TEXT("试验台报告")), false, [this]()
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
                                [ MakeHomeModeCard(1, TEXT("无限高速"), TEXT("双主题高速\n车流巡航与 5 km 挑战"), TEXT("atelier/thumb-highway.png"), TEXT("无限"), true) ]
                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 12.0f))
                                [ MakeHomeModeCard(2, TEXT("自由探索"), TEXT("8 条山海路线\n自由驾驶与赏景"), TEXT("atelier/thumb-free.png"), TEXT("8 图")) ]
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
                            return FText::FromString(TEXT("↑ ↓ 选择   Enter 确认   N 切电台   M 静音"));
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
                            [ SNew(STextBlock).Text(FText::FromString(TEXT("自由驾驶与赏景  /  8 张主题场景"))).Font(FontRegular(13.5f)).ColorAndOpacity(DarkSub) ]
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
                        SNew(SBox).HeightOverride(118.0f)
                        [
                            SNew(SBorder)
                            .BorderImage_Lambda([this, MapId]() -> const FSlateBrush*
                            {
                                const bool bSel = GM.IsValid() && GM->SelectedEndlessMapId == MapId;
                                return bSel ? &Surfaces().CardActive : &Surfaces().CardIdle;
                            })
                            .Padding(FMargin(12.0f, 10.0f, 16.0f, 10.0f))
                            [
                                SNew(SHorizontalBox)
                                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(0.0f, 0.0f, 16.0f, 0.0f))
                                [
                                    SNew(SBox).WidthOverride(168.0f).HeightOverride(94.0f)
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
                                            .Font(FontBold(19.0f))
                                            .ColorAndOpacity_Lambda([this, MapId]() -> FSlateColor
                                            {
                                                return (GM.IsValid() && GM->SelectedEndlessMapId == MapId) ? Amber : White;
                                            })
                                        ]
                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(FMargin(10.0f, 0.0f, 0.0f, 0.0f))
                                        [ MakePillBadge(FText::FromString(ThemeTag), TagBg, TagFg, 10.5f) ]
                                    ]
                                    + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 6.0f, 0.0f, 0.0f))
                                    [
                                        SNew(STextBlock)
                                        .Text(FText::FromString(Desc))
                                        .Font(FontRegular(13.0f)).ColorAndOpacity(Soft).AutoWrapText(true)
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
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 6.0f, 0.0f, 10.0f))
                            [
                                MakeHighwayCard(
                                    TEXT("expressway-morning"),
                                    TEXT("晴晨滨海直道"),
                                    TEXT("晴晨蔚蓝 · 三车道直道"),
                                    TEXT("开阔三车道滨海高速，视野通透、车流穿梭畅快淋漓。"),
                                    TEXT("maps/expressway-morning.png"),
                                    SteelBg, SteelText)
                            ]
                            + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 0.0f, 0.0f, 16.0f))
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
                                                        const bool bAmber = GM.IsValid() && GM->SelectedEndlessMapId == TEXT("expressway-amber");
                                                        return FText::FromString(bAmber ? TEXT("暮金红岩弯坡") : TEXT("晴晨滨海直道"));
                                                    })
                                                    .Font(FontBold(28.0f)).ColorAndOpacity(White)
                                                ]
                                                + SVerticalBox::Slot().AutoHeight().Padding(FMargin(0.0f, 3.0f, 0.0f, 0.0f))
                                                [
                                                    SNew(STextBlock)
                                                    .Text_Lambda([this]()
                                                    {
                                                        const bool bAmber = GM.IsValid() && GM->SelectedEndlessMapId == TEXT("expressway-amber");
                                                        return FText::FromString(bAmber
                                                            ? TEXT("暮金晚阳 · 起伏弯坡高速")
                                                            : TEXT("晴晨海湾 · 三车道滨海直道"));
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
                                                    .Text(FText::FromString(TEXT("留意前方车流变道与速度差，合理预留超车空间。行驶中随时可按 Esc 暂停或切换路段。")))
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
                                            .Text(FText::FromString(TEXT("驾驶快捷键\nW/S 油门与刹车   A/D 转向   Q/E 倒/进挡   支持标准手柄\nC 切换视角   按住 V 后视   R 原地复位   Shift+R 重开\nT 一键 AI 驾驶（转向/刹车即接管）   F9 实驾遥测   N 切电台   M 静音   Esc 暂停")))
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
                                    const bool bIsEndless = GM.IsValid() && (GM->RunMode == TEXT("endless") || GM->RunMode == TEXT("distance_challenge"));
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
                                MakeAtelierButtonText(TEXT("返回主页"), false, [this]()
                                {
                                    if (GM.IsValid())
                                    {
                                        GM->CurrentScreen = EAtelierScreen::Home;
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
                                        if (GM->RunMode == TEXT("endless"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("无限高速 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->RunMode == TEXT("distance_challenge"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("5 公里挑战 · %s"), *GM->ActiveMapName));
                                        }
                                        if (GM->RunMode == TEXT("free_drive"))
                                        {
                                            return FText::FromString(FString::Printf(TEXT("自由驾驶 · %s"), *GM->ActiveMapName));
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

                AddStepperSettingRow(TEXT("车载电台"), TEXT("驾驶中也可按 N 切换频道"),
                    [this]() { return GM.IsValid() ? GM->RadioName : TEXT("海岸 FM"); },
                    TEXT("切换车载电台频道，支持暂停续播。选择“关闭”仅保留引擎与环境声。"),
                    TEXT("默认：海岸 FM  ·  立即生效"),
                    [this]() { if (GM.IsValid()) GM->SendJsonCommand(TEXT("{\"op\":\"cycle_radio\",\"step\":-1}")); },
                    [this]() { if (GM.IsValid()) GM->SendJsonCommand(TEXT("{\"op\":\"cycle_radio\",\"step\":1}")); });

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

            // 11. AI 车手名册动态重建（仅名册或激活车手变更时刷新）
            if (AiRosterBox.IsValid())
            {
                FString RosterKey = GM->AiTrainingDriverId + TEXT("|");
                for (const FAiDriverItem& D : GM->AiRoster)
                {
                    RosterKey += FString::Printf(TEXT("%s:%d:%.0f:%s;"), *D.DriverId, D.Generation, D.BestDistanceM, *D.LicenseTier);
                }
                if (RosterKey != CachedAiRosterKey)
                {
                    CachedAiRosterKey = RosterKey;
                    AiRosterBox->ClearChildren();
                    for (const FAiDriverItem& D : GM->AiRoster)
                    {
                        const FString Did = D.DriverId;
                        const bool bActive = (Did == GM->AiTrainingDriverId);
                        AiRosterBox->AddSlot().AutoHeight().Padding(0.0f, 0.0f, 0.0f, 5.0f)
                        [
                            SNew(SHorizontalBox)
                            + SHorizontalBox::Slot().FillWidth(1.0f)
                            [
                                SNew(SButton).ButtonStyle(FCoreStyle::Get(), "NoBorder").ContentPadding(FMargin(0.0f))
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
                                        + SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
                                        [
                                            SNew(STextBlock)
                                            .Text(FText::FromString(FString::Printf(TEXT("%s  Gen %d  [%s]"), *D.Name, D.Generation, *D.LicenseTier)))
                                            .Font(FontBold(12.5f)).ColorAndOpacity(bActive ? Amber : White)
                                        ]
                                        + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
                                        [
                                            SNew(STextBlock)
                                            .Text(FText::FromString(FString::Printf(TEXT("%.0fm"), D.BestDistanceM)))
                                            .Font(FontRegular(12.0f)).ColorAndOpacity(Soft)
                                        ]
                                    ]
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
