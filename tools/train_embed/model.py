"""The card model: a small pretrained picture model with a 256-number head."""
import torch, torch.nn as nn, torch.nn.functional as F, timm

MEAN = torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1)
STD = torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1)


class Embedder(nn.Module):
    """uint8 NHWC card pictures → 256 numbers of length 1."""

    def __init__(self, arch="mobilenetv3_large_100", dim=256, pretrained=True):
        super().__init__()
        self.body = timm.create_model(arch, pretrained=pretrained, num_classes=0)
        with torch.no_grad():
            n = self.body(torch.zeros(1, 3, 224, 160)).shape[1]
        self.head = nn.Linear(n, dim)

    def forward(self, x):
        x = x.permute(0, 3, 1, 2).float() / 255.0
        x = (x - MEAN) / STD
        return F.normalize(self.head(self.body(x)), dim=1)


class CosFace(nn.Module):
    def __init__(self, n, dim=256, s=30.0, m=0.25):
        super().__init__()
        self.w = nn.Parameter(torch.randn(n, dim) * 0.01)
        self.s, self.m = s, m

    def forward(self, e, y):
        cos = e @ F.normalize(self.w, dim=1).T
        cos = cos - self.m * F.one_hot(y, cos.shape[1])
        return F.cross_entropy(self.s * cos, y)
