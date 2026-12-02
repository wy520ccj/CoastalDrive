#include "CoastalAtelierAssets.h"

#include "Engine/Texture2D.h"
#include "ImageUtils.h"
#include "Misc/Paths.h"
#include "Fonts/CompositeFont.h"

namespace AtelierTheme
{
    static TSharedPtr<const FCompositeFont> MakeProjectFont(const TCHAR* Filename)
    {
        const FString FontDir = FPaths::ConvertRelativePathToFull(FPaths::ProjectContentDir() / TEXT("Fonts"));
        TSharedRef<FCompositeFont> Font = MakeShared<FCompositeFont>(
            NAME_None, FontDir / Filename, EFontHinting::AutoLight, EFontLoadingPolicy::LazyLoad);
        Font->FallbackTypeface.Typeface.AppendFont(
            NAME_None, FontDir / TEXT("SourceHanSansSC-Bold.otf"), EFontHinting::AutoLight, EFontLoadingPolicy::LazyLoad);

        // 重置图标的 U+21BA 由 UE 随包字体补齐，中文回退字体不含此字形。
        FCompositeSubFont& Symbols = Font->SubTypefaces.AddDefaulted_GetRef();
        Symbols.CharacterRanges.Add(FInt32Range(0x21BA, 0x21BB));
        Symbols.Typeface.AppendFont(NAME_None, FPaths::EngineContentDir() / TEXT("Slate/Fonts/DroidSansFallback.ttf"),
            EFontHinting::AutoLight, EFontLoadingPolicy::LazyLoad);
        return Font;
    }

    FSlateFontInfo FontBold(float SizePt)
    {
        static const TSharedPtr<const FCompositeFont> Font = MakeProjectFont(TEXT("ChillRoundGothic_Heavy.otf"));
        return FSlateFontInfo(Font, SizePt);
    }

    FSlateFontInfo FontRegular(float SizePt)
    {
        static const TSharedPtr<const FCompositeFont> Font = MakeProjectFont(TEXT("ChillRoundGothic_Bold.otf"));
        return FSlateFontInfo(Font, SizePt);
    }

    FSlateFontInfo FontDisplay(float SizePt)
    {
        static const TSharedPtr<const FCompositeFont> Font = MakeProjectFont(TEXT("ChakraPetch-BoldItalic.ttf"));
        return FSlateFontInfo(Font, SizePt);
    }

    static FSlateFontInfo OutlineHudFont(FSlateFontInfo Font)
    {
        Font.OutlineSettings.OutlineSize = 1;
        Font.OutlineSettings.OutlineColor = FLinearColor::FromSRGBColor(FColor(8, 12, 18, 225));
        return Font;
    }

    FSlateFontInfo FontHudBold(float SizePt)
    {
        return OutlineHudFont(FontBold(SizePt));
    }

    FSlateFontInfo FontHudRegular(float SizePt)
    {
        return OutlineHudFont(FontRegular(SizePt));
    }

    FSlateFontInfo FontHudDisplay(float SizePt)
    {
        return OutlineHudFont(FontDisplay(SizePt));
    }

    const FSurfaces& Surfaces()
    {
        static const FSurfaces CachedSurfaces;
        return CachedSurfaces;
    }

    FString FormatStars(int32 Stars)
    {
        FString Out;
        for (int32 i = 0; i < 3; ++i)
        {
            Out += (i < Stars) ? TEXT("★ ") : TEXT("☆ ");
        }
        return Out.TrimEnd();
    }

    FString FormatTimeCs(double Seconds)
    {
        const int32 Cs = FMath::Max(0, FMath::FloorToInt(Seconds * 100.0));
        const int32 Min = Cs / 6000;
        const double Sec = double(Cs % 6000) / 100.0;
        return FString::Printf(TEXT("%02d:%05.2f"), Min, Sec);
    }

    FString CarThumbPath(const FString& DesignId)
    {
        static const TSet<FString> Known = {
            TEXT("game-tuned"),
            TEXT("coastal-hatch"),
            TEXT("coastal-roadster"),
            TEXT("gr86-2022-premium-6mt"),
            TEXT("coastal-gt"),
            TEXT("club-coupe"),
            TEXT("subaru-wrx-sti"),
            TEXT("porsche-930"),
        };
        const FString Key = Known.Contains(DesignId) ? DesignId : TEXT("game-tuned");
        return FString::Printf(TEXT("garage-v2/car-%s.png"), *Key);
    }
}

FCoastalAtelierAssets& FCoastalAtelierAssets::Get()
{
    static FCoastalAtelierAssets Instance;
    return Instance;
}

const FSlateBrush* FCoastalAtelierAssets::GetBrush(const FString& RelativePngPath)
{
    if (const TSharedPtr<FSlateBrush>* Found = Brushes.Find(RelativePngPath))
    {
        return Found->Get();
    }

    const FString FullPath = FPaths::ConvertRelativePathToFull(FPaths::ProjectContentDir() / TEXT("UI") / RelativePngPath);
    if (!FPaths::FileExists(FullPath))
    {
        Brushes.Add(RelativePngPath, nullptr);
        return nullptr;
    }

    UTexture2D* Tex = FImageUtils::ImportFileAsTexture2D(FullPath);
    if (!Tex)
    {
        Brushes.Add(RelativePngPath, nullptr);
        return nullptr;
    }

    Tex->AddToRoot();
    Tex->NeverStream = true;
    Tex->SRGB = true;
    Tex->LODGroup = TEXTUREGROUP_UI;
    Tex->Filter = TF_Bilinear;
    Tex->AddressX = TA_Clamp;
    Tex->AddressY = TA_Clamp;
    Tex->UpdateResource();
    PinnedTextures.Add(Tex);

    TSharedPtr<FSlateBrush> Brush = MakeShared<FSlateBrush>();
    Brush->SetResourceObject(Tex);
    Brush->ImageSize = FVector2D(float(Tex->GetSizeX()), float(Tex->GetSizeY()));
    Brush->DrawAs = ESlateBrushDrawType::Image;
    Brush->Tiling = ESlateBrushTileType::NoTile;

    Brushes.Add(RelativePngPath, Brush);
    return Brush.Get();
}

void FCoastalAtelierAssets::Shutdown()
{
    Brushes.Reset();
    for (UTexture2D* Tex : PinnedTextures)
    {
        if (IsValid(Tex))
        {
            Tex->RemoveFromRoot();
        }
    }
    PinnedTextures.Reset();
}
