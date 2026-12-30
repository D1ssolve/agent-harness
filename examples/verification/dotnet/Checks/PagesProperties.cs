using FsCheck;
using FsCheck.Xunit;
using Xunit;

namespace CommitVerdict.Pilot;

public class PagesProperties
{
    [Property(MaxTest = 200, Replay = "12345,67890")]
    public bool CoversItems(NonNegativeInt itemCount)
    {
        long items = itemCount.Get;
        long pages = Pagination.Count((int)items);
        return pages >= 0 && 4 * pages >= items
            && (pages == 0 || 4 * (pages - 1) < items);
    }

    [Theory]
    [InlineData(0, 0)]
    [InlineData(1, 1)]
    [InlineData(3, 1)]
    [InlineData(4, 1)]
    [InlineData(5, 2)]
    [InlineData(8, 2)]
    [InlineData(int.MaxValue, 536870912)]
    public void Boundaries(int items, int expected)
    {
        Assert.Equal(expected, Pagination.Count(items));
    }
}
